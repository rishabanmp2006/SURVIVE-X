"""Automated regression and verification test suite for SURVIVE-X."""
import sys
from pathlib import Path

# Ensure root workspace, tools, and tests directory are in sys.path
_ROOT = str(Path(__file__).resolve().parent.parent)
_TESTS = str(Path(__file__).resolve().parent)
_TOOLS_BENCH = str(Path(__file__).resolve().parent.parent / "tools" / "benchmarks")
_TOOLS_DATA = str(Path(__file__).resolve().parent.parent / "tools" / "data")

for p in (_ROOT, _TESTS, _TOOLS_BENCH, _TOOLS_DATA):
    if p not in sys.path:
        sys.path.insert(0, p)
