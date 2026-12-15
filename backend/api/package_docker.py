#!/usr/bin/env python3
"""
Package the API Lambda (see ../lambda_build.py; no Docker needed).

    uv run package_docker.py            # build api_lambda.zip
    uv run package_docker.py --deploy   # build and update the deployed function

The first deployment, and any change of settings, goes through terraform/7_frontend.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from lambda_build import main  # noqa: E402

FILES = ["lambda_handler.py", "main.py", "lookup.py"]

if __name__ == "__main__":
    main(__file__, "api", FILES)
