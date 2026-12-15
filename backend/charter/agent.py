"""
Chart Maker Agent - creates visualization data for portfolio analysis.
"""

import os
import logging
from typing import Dict, Any, Optional

from agents.extensions.models.litellm_model import LitellmModel

from src.catalogue import label, safe_name
from templates import CHARTER_INSTRUCTIONS, create_charter_task

logger = logging.getLogger()

NOT_CLASSIFIED = {"not_classified_yet": 100}


def position_value(position: Dict[str, Any]) -> Optional[float]:
    """A holding's value in rupees, or None when it has no price yet."""
    price = (position.get("instrument") or {}).get("current_price")
    return None if price in (None, "") else float(position.get("quantity", 0)) * float(price)


def holding_label(position: Dict[str, Any]) -> str:
    symbol = position.get("symbol") or ""
    return safe_name(label(symbol, (position.get("instrument") or {}).get("name"))) or symbol


def analyze_portfolio(portfolio_data: Dict[str, Any]) -> str:
    """
    Analyze the portfolio to understand its composition and calculate key metrics.
    Returns detailed breakdown of positions, accounts, and calculated allocations.
    """
    result = []
    total_value = 0.0
    position_values = {}
    account_totals = {}
    unpriced = []

    # Calculate position values and totals
    for account in portfolio_data.get("accounts", []):
        account_name = account.get("name", "Unknown")
        account_type = account.get("type", "unknown")
        # Handle None or missing cash_balance
        cash_balance = account.get("cash_balance")
        if cash_balance is None or cash_balance == "":
            cash = 0.0
        else:
            cash = float(cash_balance)

        if account_name not in account_totals:
            account_totals[account_name] = {"value": 0, "type": account_type}

        account_totals[account_name]["value"] += cash
        total_value += cash

        for position in account.get("positions", []):
            name = holding_label(position)
            value = position_value(position)
            if value is None:
                unpriced.append(name)
                continue
            position_values[name] = position_values.get(name, 0) + value
            account_totals[account_name]["value"] += value
            total_value += value

    # Build analysis summary
    result.append("Portfolio Analysis:")
    result.append(f"Total Value: ₹{total_value:,.2f}")
    result.append(f"Number of Accounts: {len(account_totals)}")
    result.append(f"Number of Positions: {len(position_values)}")
    if unpriced:
        result.append(f"Not priced yet, so left out of every figure: {', '.join(unpriced)}")

    result.append("\nAccount Breakdown:")
    for name, data in account_totals.items():
        pct = (data["value"] / total_value * 100) if total_value > 0 else 0
        result.append(f"  {name} ({data['type']}): ₹{data['value']:,.2f} ({pct:.1f}%)")

    result.append("\nTop Holdings by Value:")
    sorted_positions = sorted(position_values.items(), key=lambda x: x[1], reverse=True)[:10]
    for symbol, value in sorted_positions:
        pct = (value / total_value * 100) if total_value > 0 else 0
        result.append(f"  {symbol}: ₹{value:,.2f} ({pct:.1f}%)")

    # Calculate aggregated allocations for the agent
    result.append("\nCalculated Allocations:")
    
    # Asset class aggregation
    asset_classes = {}
    regions = {}
    sectors = {}
    
    for account in portfolio_data.get("accounts", []):
        for position in account.get("positions", []):
            instrument = position.get("instrument", {})
            value = position_value(position)
            if value is None:
                continue

            # Aggregate asset classes
            for asset_class, pct in (instrument.get("allocation_asset_class") or NOT_CLASSIFIED).items():
                asset_value = value * (pct / 100)
                asset_classes[asset_class] = asset_classes.get(asset_class, 0) + asset_value
            
            # Aggregate regions
            for region, pct in (instrument.get("allocation_regions") or NOT_CLASSIFIED).items():
                region_value = value * (pct / 100)
                regions[region] = regions.get(region, 0) + region_value
            
            # Aggregate sectors
            for sector, pct in (instrument.get("allocation_sectors") or NOT_CLASSIFIED).items():
                sector_value = value * (pct / 100)
                sectors[sector] = sectors.get(sector, 0) + sector_value
    
    # Add cash to asset classes
    total_cash = sum(
        float(acc.get("cash_balance")) if acc.get("cash_balance") is not None else 0
        for acc in portfolio_data.get("accounts", [])
    )
    if total_cash > 0:
        asset_classes["cash"] = asset_classes.get("cash", 0) + total_cash
    
    result.append("\nAsset Classes:")
    for asset_class, value in sorted(asset_classes.items(), key=lambda x: x[1], reverse=True):
        result.append(f"  {asset_class}: ₹{value:,.2f}")
    
    result.append("\nGeographic Regions:")
    for region, value in sorted(regions.items(), key=lambda x: x[1], reverse=True):
        result.append(f"  {region}: ₹{value:,.2f}")
    
    result.append("\nSectors:")
    for sector, value in sorted(sectors.items(), key=lambda x: x[1], reverse=True)[:10]:
        result.append(f"  {sector}: ₹{value:,.2f}")

    return "\n".join(result)


def create_agent(job_id: str, portfolio_data: Dict[str, Any], db=None):
    """Create the charter agent without tools - will output JSON directly."""
    
    # Get model configuration
    model_id = os.getenv("BEDROCK_MODEL_ID", "us.anthropic.claude-3-7-sonnet-20250219-v1:0")
    # Set region for LiteLLM Bedrock calls
    bedrock_region = os.getenv("BEDROCK_REGION", "us-west-2")
    os.environ["AWS_REGION_NAME"] = bedrock_region
    
    logger.info(f"Charter: Creating agent with model_id={model_id}, region={bedrock_region}")
    logger.info(f"Charter: Job ID: {job_id}")
    
    model = LitellmModel(model=f"bedrock/{model_id}")
    
    # Analyze the portfolio upfront
    portfolio_analysis = analyze_portfolio(portfolio_data)
    logger.info(f"Charter: Portfolio analysis generated, length: {len(portfolio_analysis)}")
    
    # Create the task using template
    task = create_charter_task(portfolio_analysis, portfolio_data)
    
    logger.info(f"Charter: Task created, length: {len(task)} characters")
    
    # Return model and task (no tools or context needed)
    return model, task