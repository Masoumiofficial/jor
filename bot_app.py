"""ParsPack Python-template entrypoint for the bot service.

ParsPack runs the file named by the APP_FILE environment variable, so set
APP_FILE=bot_app.py for the bot app. This shim delegates to the shared PaaS
launcher, which runs migrations (serialized across services) and then execs
apps/bot/main.py.
"""

import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.argv = [str(ROOT / "scripts" / "deploy" / "run_paas_service.py"), "bot"]
runpy.run_path(str(ROOT / "scripts" / "deploy" / "run_paas_service.py"), run_name="__main__")
