"""Lambda handler for the FastAPI application."""

from mangum import Mangum
from main import app  # the package is flat, like the agents': main.py and lookup.py sit next to this file

# API Gateway passes the full path including /api/ prefix
handler = Mangum(app, lifespan="off")
