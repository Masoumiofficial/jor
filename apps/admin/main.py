"""Web admin panel entry point: python apps/admin/main.py"""

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from dating_bot.interfaces.admin_panel.app import run_admin_panel

if __name__ == "__main__":
    run_admin_panel()
