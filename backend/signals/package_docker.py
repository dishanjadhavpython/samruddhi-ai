#!/usr/bin/env python3
"""
Package the Signals (daily market note) Lambda (see ../lambda_build.py; no Docker needed).

    uv run package_docker.py            # build signals_lambda.zip
    uv run package_docker.py --deploy   # build and update the deployed function
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from lambda_build import main  # noqa: E402

FILES = ["lambda_handler.py", "agent.py", "templates.py", "observability.py"]

if __name__ == "__main__":
    main(__file__, "signals", FILES)
