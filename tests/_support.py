"""Test support: expose tap scripts to unittest imports."""

from __future__ import annotations

import sys
from pathlib import Path

TAP_ROOT = Path(__file__).resolve().parents[1]

if str(TAP_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(TAP_ROOT / "scripts"))
