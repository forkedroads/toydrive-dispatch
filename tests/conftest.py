"""Shared pytest fixtures for ToyDrive Dispatch."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / "skills" / "toydrive"
WEB_DIR = REPO_ROOT / "web"
CLI_PATH = SKILL_DIR / "toydrive_cli.py"
FIXTURE_CITYTEAM = REPO_ROOT / "tests" / "fixtures" / "sample_cityteam.html"
SOURCES_YAML = REPO_ROOT / "config" / "sources.yaml"
DEMO_NEEDS_YAML = REPO_ROOT / "config" / "demo_needs.yaml"

for _path in (str(SKILL_DIR), str(WEB_DIR), str(REPO_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated DB/ICS paths and clean safety-relevant env vars."""
    db = tmp_path / "toydrive.db"
    ics = tmp_path / "ics"
    monkeypatch.setenv("TOYDRIVE_DB_PATH", str(db))
    monkeypatch.setenv("TOYDRIVE_ICS_DIR", str(ics))
    monkeypatch.setenv("BOARD_PIN", "1225")
    monkeypatch.setenv("ENABLE_SCALEDOWN", "false")
    monkeypatch.setenv("TOYDRIVE_SKIP_DOTENV", "1")
    for var in (
        "TEST_RECIPIENT_EMAIL",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USERNAME",
        "SMTP_PASSWORD",
        "SMTP_FROM_NAME",
        "SCALEDOWN_API_KEY",
        "SCALEDOWN_API_URL",
    ):
        monkeypatch.delenv(var, raising=False)
    return {"db": db, "ics": ics, "tmp": tmp_path}


@pytest.fixture
def cli(env):
    """Run toydrive_cli.py as a subprocess; returns (CompletedProcess, parsed_json)."""

    def _run(*args: str, input_data: str | None = None, expect_ok: bool | None = True):
        proc = subprocess.run(
            [sys.executable, str(CLI_PATH), *args],
            input=input_data,
            capture_output=True,
            text=True,
            env=os.environ.copy(),
            cwd=str(REPO_ROOT),
        )
        stdout = proc.stdout.strip()
        payload: dict = {}
        if stdout:
            try:
                payload = json.loads(stdout.splitlines()[-1])
            except json.JSONDecodeError:
                payload = {"_raw": stdout}
        if expect_ok is True and proc.returncode != 0:
            raise AssertionError(
                f"CLI failed ({proc.returncode}): args={args} stdout={proc.stdout} stderr={proc.stderr}"
            )
        return proc, payload

    return _run
