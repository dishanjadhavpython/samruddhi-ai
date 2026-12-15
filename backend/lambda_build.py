"""
Build and deploy Lambda packages without Docker.

uv downloads the wheels for Lambda's platform (Python 3.12 on Linux x86_64)
whatever machine you build on, so a package built on a Mac or Windows runs on
Lambda. Each agent's package_docker.py calls main() with its own modules:

    uv run package_docker.py            # build <name>_lambda.zip
    uv run package_docker.py --deploy   # build and update <prefix>-<name>
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Iterable, List, Optional

BACKEND = Path(__file__).parent.absolute()
PLATFORM = "x86_64-manylinux_2_28"  # Amazon Linux 2023, which runs Lambda's python3.12
PYTHON = "3.12"
MAX_UNZIPPED_MB = 250  # Lambda's limit
MAX_UPLOAD_MB = 50  # a larger zip has to go through S3, which Terraform does
SKIP_PACKAGES = ("pyperclip",)  # a clipboard library; useless on Lambda
ELF_X86_64 = (b"\x7fELF", 0x3E)


def run(cmd: List[str], cwd: Optional[Path] = None) -> str:
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Command failed: {' '.join(map(str, cmd))}\n{result.stderr}", file=sys.stderr)
        sys.exit(1)
    return result.stdout


def pinned_requirements(exported: str) -> List[str]:
    """Lines of `uv export`, without the local database package (installed separately) and unused packages."""
    lines = []
    for line in exported.splitlines():
        text = line.strip()
        if not text or text.startswith(("#", "-e ", "./", "../")) or text.startswith(SKIP_PACKAGES):
            continue
        lines.append(text)
    return lines


def foreign_binaries(package_dir: Path) -> List[str]:
    """Compiled files that aren't Linux x86_64, which would fail to import on Lambda."""
    wrong = []
    for path in [*package_dir.rglob("*.so"), *package_dir.rglob("*.so.*"), *package_dir.rglob("*.dylib"), *package_dir.rglob("*.pyd")]:
        with open(path, "rb") as f:
            head = f.read(20)
        if head[:4] != ELF_X86_64[0] or head[18] != ELF_X86_64[1]:
            wrong.append(str(path.relative_to(package_dir)))
    return wrong


def install(project_dir: Path, package_dir: Path, workdir: Path) -> None:
    """The project's locked dependencies, then the shared database package, for Lambda's platform."""
    print("Exporting requirements from uv.lock...")
    exported = run(["uv", "export", "--no-hashes", "--no-emit-project", "--no-dev"], cwd=project_dir)
    requirements = workdir / "requirements.txt"
    requirements.write_text("\n".join(pinned_requirements(exported)) + "\n")

    target = ["--target", str(package_dir), "--python-platform", PLATFORM, "--python-version", PYTHON]
    print("Downloading Linux wheels...")
    run(["uv", "pip", "install", *target, "--only-binary", ":all:", "-r", str(requirements)], cwd=workdir)
    run(["uv", "pip", "install", *target, "--no-deps", str(BACKEND / "database")], cwd=workdir)


def build(project_dir: Path, files: Iterable[str], zip_name: str) -> Path:
    project_dir = Path(project_dir).absolute()
    with tempfile.TemporaryDirectory() as temp:
        workdir = Path(temp)
        package_dir = workdir / "package"
        package_dir.mkdir()
        install(project_dir, package_dir, workdir)
        for name in files:
            destination = package_dir / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(project_dir / name, destination)

        wrong = foreign_binaries(package_dir)
        if wrong:
            print(f"These files aren't built for Lambda (Linux x86_64): {wrong[:5]}", file=sys.stderr)
            sys.exit(1)

        contents = sorted(
            p for p in package_dir.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.name not in (".lock", ".gitignore")
        )
        unzipped = sum(p.stat().st_size for p in contents) / 1e6
        if unzipped > MAX_UNZIPPED_MB:
            print(f"{zip_name} is {unzipped:.0f} MB unzipped; Lambda allows {MAX_UNZIPPED_MB} MB", file=sys.stderr)
            sys.exit(1)

        zip_path = project_dir / zip_name
        zip_path.unlink(missing_ok=True)
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in contents:
                archive.write(path, path.relative_to(package_dir))
    print(f"Package created: {zip_path} ({zip_path.stat().st_size / 1e6:.1f} MB, {unzipped:.0f} MB unzipped)")
    return zip_path


def deploy(zip_path: Path, name: str) -> None:
    """Update an existing function's code; Terraform creates it the first time."""
    size = zip_path.stat().st_size / 1e6
    if size > MAX_UPLOAD_MB:
        print(f"{zip_path.name} is {size:.0f} MB, too big to upload directly: run terraform plan and apply instead.", file=sys.stderr)
        sys.exit(1)

    import boto3
    from dotenv import load_dotenv

    load_dotenv(override=True)
    function_name = f"{os.getenv('NAME_PREFIX', 'samruddhi')}-{name}"
    client = boto3.client("lambda", region_name=os.getenv("DEFAULT_AWS_REGION", "us-east-1"))
    try:
        response = client.update_function_code(FunctionName=function_name, ZipFile=zip_path.read_bytes())
    except client.exceptions.ResourceNotFoundException:
        print(f"{function_name} not found. Deploy it with Terraform first.", file=sys.stderr)
        sys.exit(1)
    print(f"Updated {response['FunctionArn']}")


def main(script: str, name: str, files: Iterable[str], function: Optional[str] = None) -> None:
    """Command line for one Lambda: script is the caller's __file__."""
    parser = argparse.ArgumentParser(description=f"Package the {name} Lambda")
    parser.add_argument("--deploy", action="store_true", help="update the deployed function after packaging")
    args = parser.parse_args()
    zip_path = build(Path(script).parent, files, f"{name}_lambda.zip")
    if args.deploy:
        deploy(zip_path, function or name)
