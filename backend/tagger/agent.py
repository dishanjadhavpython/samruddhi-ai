"""
InstrumentTagger Agent - estimates what an ETF or mixed fund holds.

Companies and most mutual funds are classified from exchange and AMFI data
when they are added (src/catalogue.py). This agent only sees what those can't
settle, and it only returns allocations: names, types and prices always come
from the data feeds.
"""

import asyncio
import os
from typing import Dict, List, Tuple
import logging

from pydantic import BaseModel, Field, field_validator, ConfigDict
from agents import Agent, Runner, trace
from agents.exceptions import ModelBehaviorError
from agents.extensions.models.litellm_model import LitellmModel
from dotenv import load_dotenv
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from litellm.exceptions import RateLimitError

from src.catalogue import safe_name
from templates import TAGGER_INSTRUCTIONS, CLASSIFICATION_PROMPT

# Load environment variables (dotenv automatically searches up the tree)
load_dotenv(override=True)

# Configure logging
logger = logging.getLogger(__name__)

# Get configuration
BEDROCK_MODEL_ID = os.getenv("BEDROCK_MODEL_ID", "us.anthropic.claude-3-7-sonnet-20250219-v1:0")
BEDROCK_REGION = os.getenv("BEDROCK_REGION", "us-west-2")

# Nova Pro's split of a broad fund is sensible but rarely adds up: 11 sectors
# come to 104-110. allocations() scales that to 100; further off is refused.
MAX_OFF_100 = 15


class AllocationBreakdown(BaseModel):
    """Allocation percentages that must sum to 100"""

    model_config = ConfigDict(extra="forbid")

    # We'll use a simplified approach with specific fields
    # Asset classes
    equity: float = Field(default=0.0, ge=0, le=100, description="Equity percentage")
    fixed_income: float = Field(default=0.0, ge=0, le=100, description="Fixed income percentage")
    real_estate: float = Field(default=0.0, ge=0, le=100, description="Real estate percentage")
    commodities: float = Field(default=0.0, ge=0, le=100, description="Commodities percentage")
    cash: float = Field(default=0.0, ge=0, le=100, description="Cash percentage")
    alternatives: float = Field(default=0.0, ge=0, le=100, description="Alternatives percentage")


class RegionAllocation(BaseModel):
    """Regional allocation percentages"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    north_america: float = Field(default=0.0, ge=0, le=100)
    europe: float = Field(default=0.0, ge=0, le=100)
    asia: float = Field(default=0.0, ge=0, le=100)
    latin_america: float = Field(default=0.0, ge=0, le=100)
    africa: float = Field(default=0.0, ge=0, le=100)
    middle_east: float = Field(default=0.0, ge=0, le=100)
    oceania: float = Field(default=0.0, ge=0, le=100)
    global_: float = Field(
        default=0.0, ge=0, le=100, alias="global", description="Global or diversified"
    )
    international: float = Field(
        default=0.0, ge=0, le=100, description="International developed markets"
    )
    india: float = Field(default=0.0, ge=0, le=100)


class SectorAllocation(BaseModel):
    """Sector allocation percentages"""

    model_config = ConfigDict(extra="forbid")

    technology: float = Field(default=0.0, ge=0, le=100)
    healthcare: float = Field(default=0.0, ge=0, le=100)
    financials: float = Field(default=0.0, ge=0, le=100)
    consumer_discretionary: float = Field(default=0.0, ge=0, le=100)
    consumer_staples: float = Field(default=0.0, ge=0, le=100)
    industrials: float = Field(default=0.0, ge=0, le=100)
    materials: float = Field(default=0.0, ge=0, le=100)
    energy: float = Field(default=0.0, ge=0, le=100)
    utilities: float = Field(default=0.0, ge=0, le=100)
    real_estate: float = Field(default=0.0, ge=0, le=100, description="Real estate sector")
    communication: float = Field(default=0.0, ge=0, le=100)
    treasury: float = Field(default=0.0, ge=0, le=100, description="Treasury bonds")
    corporate: float = Field(default=0.0, ge=0, le=100, description="Corporate bonds")
    mortgage: float = Field(default=0.0, ge=0, le=100, description="Mortgage-backed securities")
    government_related: float = Field(
        default=0.0, ge=0, le=100, description="Government-related bonds"
    )
    commodities: float = Field(default=0.0, ge=0, le=100, description="Commodities")
    diversified: float = Field(default=0.0, ge=0, le=100, description="Diversified sectors")
    other: float = Field(default=0.0, ge=0, le=100, description="Other sectors")


class InstrumentClassification(BaseModel):
    """Structured output for instrument classification"""

    model_config = ConfigDict(extra="forbid")

    # No symbol, name, type or price: those come from the data feeds, never from an LLM guess
    allocation_asset_class: AllocationBreakdown = Field(description="Asset class breakdown")
    allocation_regions: RegionAllocation = Field(description="Regional breakdown")
    allocation_sectors: SectorAllocation = Field(description="Sector breakdown")

    @field_validator("allocation_asset_class")
    def validate_asset_class_sum(cls, v: AllocationBreakdown):
        total = v.equity + v.fixed_income + v.real_estate + v.commodities + v.cash + v.alternatives
        if abs(total - 100.0) > MAX_OFF_100:
            raise ValueError(f"Asset class allocations must sum to about 100, got {total}")
        return v

    @field_validator("allocation_regions")
    def validate_regions_sum(cls, v: RegionAllocation):
        total = (
            v.north_america
            + v.europe
            + v.asia
            + v.latin_america
            + v.africa
            + v.middle_east
            + v.oceania
            + v.global_
            + v.international
            + v.india
        )
        if abs(total - 100.0) > MAX_OFF_100:
            raise ValueError(f"Regional allocations must sum to about 100, got {total}")
        return v

    @field_validator("allocation_sectors")
    def validate_sectors_sum(cls, v: SectorAllocation):
        total = (
            v.technology
            + v.healthcare
            + v.financials
            + v.consumer_discretionary
            + v.consumer_staples
            + v.industrials
            + v.materials
            + v.energy
            + v.utilities
            + v.real_estate
            + v.communication
            + v.treasury
            + v.corporate
            + v.mortgage
            + v.government_related
            + v.commodities
            + v.diversified
            + v.other
        )
        if abs(total - 100.0) > MAX_OFF_100:
            raise ValueError(f"Sector allocations must sum to about 100, got {total}")
        return v


async def classify_instrument(instrument: Dict) -> InstrumentClassification:
    """Allocations for one instrument: {symbol, name, instrument_type, category}."""
    # Set region for LiteLLM Bedrock calls
    os.environ["AWS_REGION_NAME"] = os.getenv("BEDROCK_REGION", "us-west-2")
    model = LitellmModel(model=f"bedrock/{BEDROCK_MODEL_ID}")

    task = CLASSIFICATION_PROMPT.format(
        symbol=instrument["symbol"],
        name=safe_name(instrument.get("name")) or instrument["symbol"],
        instrument_type=(instrument.get("instrument_type") or "etf").replace("_", " "),
        category=instrument.get("category") or "not given",
    )

    # The standard pattern in CLAUDE.md: structured output, so no tools
    with trace(f"Classify {instrument['symbol']}"):
        agent = Agent(
            name="InstrumentTagger",
            instructions=TAGGER_INSTRUCTIONS,
            model=model,
            tools=[],
            output_type=InstrumentClassification,
        )
        result = await Runner.run(agent, input=task, max_turns=5)
        return result.final_output_as(InstrumentClassification)


@retry(
    # Rate limits back off; allocations that don't add up to 100 get another try
    retry=retry_if_exception_type((RateLimitError, ModelBehaviorError)),
    stop=stop_after_attempt(5),
    wait=wait_exponential(multiplier=1, min=4, max=60),
    before_sleep=lambda state: logger.info(
        f"Tagger: {type(state.outcome.exception()).__name__}, retrying in {state.next_action.sleep} seconds..."
    ),
)
async def _classify_with_retry(instrument: Dict) -> InstrumentClassification:
    return await classify_instrument(instrument)


async def tag_instruments(instruments: List[Dict]) -> Tuple[List[Tuple[str, InstrumentClassification]], List[Dict]]:
    """Classify each instrument in turn. Returns ([(symbol, classification)], [{symbol, error}]).

    Each answer is paired with the symbol that was asked about, so the model
    can't send one instrument's allocations to another.
    """
    done, errors = [], []
    for i, instrument in enumerate(instruments):
        if i > 0:
            await asyncio.sleep(0.5)  # stay under Bedrock's rate limit
        symbol = instrument["symbol"]
        try:
            done.append((symbol, await _classify_with_retry(instrument)))
            logger.info(f"Classified {symbol}")
        except Exception as e:
            logger.error(f"Failed to classify {symbol}: {e}")
            errors.append({"symbol": symbol, "error": str(e)})
    return done, errors


def allocations(breakdown: BaseModel) -> Dict[str, float]:
    """A breakdown as stored: only what is held, scaled so it adds up to exactly 100."""
    held = {key: value for key, value in breakdown.model_dump(by_alias=True).items() if value > 0}
    total = sum(held.values())
    return {key: round(100 * value / total, 2) for key, value in held.items()}
