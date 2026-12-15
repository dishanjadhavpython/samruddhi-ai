# /// script
# requires-python = ">=3.12"
# dependencies = ["boto3", "python-dotenv"]
# ///
"""
Publish the built frontend (frontend/out) to the bucket and CloudFront
distribution that terraform/7_frontend created. It changes no infrastructure.

    cd frontend && npm run build
    cd ../scripts && uv run publish_frontend.py

Page files are served fresh on every visit; Next.js's hashed files under
_next/static are cached for a year. Files no longer in the build are removed
after the upload, and the CloudFront cache is cleared.
"""

import mimetypes
import os
import subprocess
import sys
import time
from pathlib import Path

import boto3
from dotenv import load_dotenv

ROOT = Path(__file__).parent.parent
OUT = ROOT / "frontend" / "out"
TERRAFORM = ROOT / "terraform" / "7_frontend"


def output(name: str) -> str:
    result = subprocess.run(["terraform", "output", "-raw", name], cwd=TERRAFORM, capture_output=True, text=True)
    if result.returncode != 0:
        sys.exit(f"terraform output {name} failed in {TERRAFORM}: deploy terraform/7_frontend first.\n{result.stderr}")
    return result.stdout.strip()


def cache_control(key: str) -> str:
    if key.startswith("_next/static/"):
        return "public, max-age=31536000, immutable"
    if key.endswith(".html"):
        return "no-cache"
    return "public, max-age=300"


def main() -> None:
    if not (OUT / "index.html").exists():
        sys.exit(f"No build in {OUT}: run `npm run build` in frontend first.")
    load_dotenv(ROOT / ".env")
    region = os.getenv("DEFAULT_AWS_REGION", "us-east-1")
    bucket = output("s3_bucket_name")
    domain = output("cloudfront_url").removeprefix("https://")

    files = [p for p in OUT.rglob("*") if p.is_file() and not p.name.startswith(".")]
    s3 = boto3.client("s3", region_name=region)
    print(f"Uploading {len(files)} files to {bucket}...")
    for path in sorted(files):
        key = path.relative_to(OUT).as_posix()
        content_type = mimetypes.guess_type(key)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in ("application/javascript", "application/json"):
            content_type += "; charset=utf-8"
        s3.upload_file(str(path), bucket, key, ExtraArgs={"ContentType": content_type, "CacheControl": cache_control(key)})

    keep = {p.relative_to(OUT).as_posix() for p in files}
    stale = [
        obj["Key"]
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket)
        for obj in page.get("Contents", [])
        if obj["Key"] not in keep
    ]
    for start in range(0, len(stale), 1000):
        s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in stale[start:start + 1000]]})
    print(f"Removed {len(stale)} files that are no longer in the build")

    cloudfront = boto3.client("cloudfront")
    distribution = next(
        (d["Id"]
         for page in cloudfront.get_paginator("list_distributions").paginate()
         for d in (page["DistributionList"].get("Items") or [])
         if d["DomainName"] == domain),
        None,
    )
    if not distribution:
        sys.exit(f"No CloudFront distribution serves {domain}")
    cloudfront.create_invalidation(
        DistributionId=distribution,
        InvalidationBatch={"Paths": {"Quantity": 1, "Items": ["/*"]}, "CallerReference": str(time.time())},
    )
    print(f"Cleared the CloudFront cache. The site: https://{domain}")


if __name__ == "__main__":
    main()
