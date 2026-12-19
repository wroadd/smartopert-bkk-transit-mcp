"""Alternate ASGI entrypoint used by some Python hosts."""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir():
    src = str(_SRC)
    if src not in sys.path:
        sys.path.insert(0, src)

from smartopert_bkk_mcp.app import app

__all__ = ["app"]
