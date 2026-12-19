"""Vercel / Grok Build entrypoint.

The hosting build loads ``main:app`` from this file. The application package
lives under ``src/``, so that directory is added to the import path when the
package is not already installed.
"""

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
