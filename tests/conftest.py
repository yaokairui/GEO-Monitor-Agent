"""Shared pytest configuration.

The test directory is added to ``sys.path`` so the explicit database helpers in
``tests/db_fixture.py`` can be imported as a plain module (the suite has no
``tests`` package).
"""

from __future__ import annotations

import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
