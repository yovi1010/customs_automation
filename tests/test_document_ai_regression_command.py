"""Tests for the Document AI packet regression command."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tools.run_document_ai_regression import (
    PRIVATE_PACKET_FIXTURE_ENV_VAR,
    build_regression_report,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_document_ai_regression_command_help_output() -> None:
    """The regression command documents CI-safe and private-fixture options."""

    result = subprocess.run(
        [sys.executable, "tools/run_document_ai_regression.py", "--help"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert "Document AI packet regression" in result.stdout
    assert "--private-fixture-root" in result.stdout
    assert PRIVATE_PACKET_FIXTURE_ENV_VAR in result.stdout


def test_document_ai_regression_report_formats_synthetic_quality_summary() -> None:
    """The CI-safe report includes the committed synthetic packet only."""

    report = build_regression_report()
    formatted = report.format()

    assert report.passed is True
    assert "Document AI quality snapshot: 1 packet(s), 1 passed, 0 failed." in formatted
    assert "- document_ai_contract_smoke: PASS" in formatted
    assert "Private packet regressions skipped" in formatted
