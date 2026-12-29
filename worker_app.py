"""ParsPack Python-template entrypoint for the arq worker.

Set APP_FILE=worker_app.py on the worker app; see bot_app.py for details.
"""

import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.argv = [str(ROOT / "scripts" / "deploy" / "run_paas_service.py"), "worker"]
runpy.run_path(str(ROOT / "scripts" / "deploy" / "run_paas_service.py"), run_name="__main__")
