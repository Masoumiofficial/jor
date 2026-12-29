"""ParsPack Python-template entrypoint for the web admin panel.

Set APP_FILE=admin_app.py on the admin app; see bot_app.py for details.
"""

import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.argv = [str(ROOT / "scripts" / "deploy" / "run_paas_service.py"), "admin"]
runpy.run_path(str(ROOT / "scripts" / "deploy" / "run_paas_service.py"), run_name="__main__")
