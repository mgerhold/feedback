#!/usr/bin/env python3
"""Run formatting, linting, type checking, and (optionally) tests for the project."""

import argparse
import subprocess  # noqa: S404 (used only to invoke fixed, trusted dev-tool commands)
import sys
from pathlib import Path
from typing import Final

REPO_ROOT = Path(__file__).resolve().parent.parent


def run(*command: str) -> int:
    print(f"$ {' '.join(command)}")
    return subprocess.run(command, cwd=REPO_ROOT, check=False).returncode  # noqa: S603 (fixed, trusted args)


def main() -> int:
    parser: Final = argparse.ArgumentParser()
    _ = parser.add_argument("--fix", action="store_true", help="apply automatic fixes")
    _ = parser.add_argument("--test", action="store_true", help="also run the test suite with coverage")
    args: Final = parser.parse_args()

    exit_code = 0

    if args.fix:
        exit_code |= run("uv", "run", "--active", "ruff", "format")
        exit_code |= run("uv", "run", "--active", "ruff", "check", "--fix")
    else:
        exit_code |= run("uv", "run", "--active", "ruff", "format", "--check")
        exit_code |= run("uv", "run", "--active", "ruff", "check")

    exit_code |= run("uv", "run", "--active", "pyright")

    if args.test:
        exit_code |= run(
            "uv",
            "run",
            "--active",
            "pytest",
            "tests/",
            "-v",
            "--cov=app",
            "--cov-branch",
            "--cov-report=term-missing:skip-covered",
            "--cov-report=html:coverage_html",
            "--cov-config=.coveragerc",
        )

    return 1 if exit_code else 0


if __name__ == "__main__":
    sys.exit(main())
