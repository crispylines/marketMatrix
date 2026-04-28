"""Script entrypoint for Massive SPY/SPX research runs.

Usage:
    python scripts\run_massive_research.py --start 2024-01-01 --end 2024-03-01
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from research.massive_spy_spx.cli import run


if __name__ == "__main__":
    raise SystemExit(run())
