"""Configuration for the new MLP preprocessing pipeline.

The main package config.py is deliberately not modified. Paths and the history
start date are imported from it; preprocessing-specific settings live here.
"""

from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = PACKAGE_ROOT / "data"
