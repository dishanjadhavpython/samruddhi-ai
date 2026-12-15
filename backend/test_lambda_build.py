"""
Lambda packaging helper tests (no AWS, no downloads).

    cd backend && uv run test_lambda_build.py
"""

import tempfile
from pathlib import Path

from lambda_build import foreign_binaries, pinned_requirements


def test_requirements_drop_local_and_unused_packages():
    exported = "# comment\n-e ./database\n../database\nboto3==1.40.29\npyperclip==1.9.0\nlxml==5.3.0 ; python_version >= '3.12'\n\n"
    assert pinned_requirements(exported) == ["boto3==1.40.29", "lxml==5.3.0 ; python_version >= '3.12'"]


def test_only_linux_x86_64_binaries_pass():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        (root / "good.so").write_bytes(b"\x7fELF" + b"\x00" * 14 + b"\x3e\x00")
        (root / "arm.so").write_bytes(b"\x7fELF" + b"\x00" * 14 + b"\xb7\x00")
        (root / "mac.so").write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 16)
        assert sorted(foreign_binaries(root)) == ["arm.so", "mac.so"]


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"✅ {name}")
