"""
InstrumentTagger Lambda Handler
Classifies financial instruments and updates the database.
"""

import os
import json
import asyncio
import logging
from typing import List, Dict, Any

from src import Database
from src import audit
from agent import allocations, tag_instruments
from templates import TAGGER_INSTRUCTIONS
from observability import observe

# Configure logging
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Initialize database
db = Database()

async def process_instruments(instruments: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Classify instruments and save the allocations of those still waiting for them."""
    logger.info(f"Classifying {len(instruments)} instruments")
    classified, errors = await tag_instruments(instruments)

    results, updated = [], []
    for symbol, classification in classified:
        saved = {
            'asset_class': allocations(classification.allocation_asset_class),
            'regions': allocations(classification.allocation_regions),
            'sectors': allocations(classification.allocation_sectors),
        }
        results.append({'symbol': symbol, **saved})
        # Touches allocations only, and only on a row marked pending
        if db.instruments.classify(symbol, **saved):
            updated.append(symbol)
        else:
            logger.info(f"{symbol} isn't waiting for a classification, so nothing was saved")

    return {'tagged': len(results), 'updated': updated, 'errors': errors, 'classifications': results}

def lambda_handler(event, context):
    """
    Lambda handler for instrument tagging.

    Expected event format:
    {
        "instruments": [
            {"symbol": "ITBEES", "name": "Nippon India ETF Nifty IT", "instrument_type": "etf", "category": null},
            ...
        ]
    }
    """
    # Wrap entire handler with observability context
    with observe():
        try:
            # Parse the event
            instruments = event.get('instruments', [])

            if not instruments:
                return {
                    'statusCode': 400,
                    'body': json.dumps({'error': 'No instruments provided'})
                }

            # Process all instruments in a single async context
            result = asyncio.run(process_instruments(instruments))

            # One record per batch: the classifications written to instruments
            audit.log_run(
                'tagger',
                job_id=event.get('job_id'),
                final=result['classifications'],
                sources={'instruments': instruments},
                extra={
                    'prompt_template_sha256': audit.sha256(TAGGER_INSTRUCTIONS),
                    'updated': result['updated'],
                    'errors': result['errors'],
                },
            )

            return {
                'statusCode': 200,
                'body': json.dumps(result)
            }

        except Exception as e:
            logger.error(f"Lambda handler error: {e}")
            return {
                'statusCode': 500,
                'body': json.dumps({'error': str(e)})
            }