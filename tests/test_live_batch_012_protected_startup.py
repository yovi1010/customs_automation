"""Subprocess regressions for protected-environment session secrets."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from customs_assistant.core.config import DEVELOPMENT_SESSION_SECRET


@pytest.mark.parametrize("environment", ["demo", "beta", "prod", "production"])
def test_protected_app_startup_rejects_known_development_secret(environment: str) -> None:
    """The app import must fail before creating a forgeable protected session."""

    env = os.environ.copy()
    env["CUSTOMS_ENV"] = environment
    env["SESSION_SECRET"] = DEVELOPMENT_SESSION_SECRET
    env["PYTHONIOENCODING"] = "utf-8"

    result = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        capture_output=True,
        text=True,
        env=env,
        cwd=Path(__file__).parents[1],
        timeout=15,
    )

    assert result.returncode != 0
    output = result.stdout + result.stderr
    assert "SESSION_SECRET" in output
    assert DEVELOPMENT_SESSION_SECRET not in output


def test_unknown_app_environment_fails_closed() -> None:
    """A misspelled production environment must not fall back to development."""

    env = os.environ.copy()
    env["CUSTOMS_ENV"] = "prd-typo"
    env["SESSION_SECRET"] = "synthetic-production-secret"
    env["PYTHONIOENCODING"] = "utf-8"

    result = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        capture_output=True,
        text=True,
        env=env,
        cwd=Path(__file__).parents[1],
        timeout=15,
    )

    assert result.returncode != 0
    assert "CUSTOMS_ENV" in result.stdout + result.stderr
