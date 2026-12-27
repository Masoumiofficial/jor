"""Worker entry point: python apps/worker/main.py"""

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from dating_bot.interfaces.worker.app import run_worker

if __name__ == "__main__":
    run_worker()
