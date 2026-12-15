"""Ensure `services/engine` is on sys.path so `from tests.*` works from repo root."""

import sys
from pathlib import Path

_ENGINE_ROOT = str(Path(__file__).resolve().parent.parent)
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)
