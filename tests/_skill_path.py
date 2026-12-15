"""Load the same engine package as scripts/paper.py, including in a standalone checkout."""

import sys
from pathlib import Path

SCRIPTS = str(Path(__file__).resolve().parents[1] / "paper-bilingual/scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)
