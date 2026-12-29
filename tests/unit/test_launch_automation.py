"""Launch automation (Phase 10): bootstrap script safety + dry-run."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP = ROOT / "scripts" / "deploy" / "bootstrap_server.sh"


def test_bootstrap_script_syntax_and_safety_markers():
    if shutil.which("bash") is None:
        return
    script = BOOTSTRAP.read_text()
    result = subprocess.run(["bash", "-n", str(BOOTSTRAP)], check=False, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "set -euo pipefail" in script
    assert "DRY_RUN" in script
    assert "ufw allow OpenSSH" in script  # ssh first: no lockout
    assert "ufw allow 443/tcp" in script
    assert "chmod 600" in script
    assert "dating-bot-backup" in script  # cron marker
    assert "preflight.py" in script
    assert "docker-compose.prod.yml" in script
    # No literal secrets may be baked into the script.
    assert "BOT_TOKEN=" not in script.split("BOT_TOKEN:-")[0].split("BOT_TOKEN=")[-1]


def test_bootstrap_dry_run_prints_plan_without_writing(tmp_path):
    if shutil.which("bash") is None:
        return
    app_dir = tmp_path / "app"
    env = {
        **os.environ,
        "DRY_RUN": "1",
        "DOMAIN": "bot.example.com",
        "BOT_TOKEN": "123456:dry-run-token",
        "ADMIN_OWNER_TELEGRAM_IDS": "424242",
        "APP_DIR": str(app_dir),
        "BACKUP_DIR": str(app_dir / "backups"),
    }
    result = subprocess.run(
        ["bash", str(BOOTSTRAP)], check=False, capture_output=True, text=True, env=env, timeout=60
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout
    assert "ufw allow 443/tcp" in out
    assert "docker compose" in out
    assert "preflight.py" in out
    assert "dating-bot-backup" in out
    # Dry-run must not create the app dir/env file.
    assert not (app_dir / ".env").exists()
