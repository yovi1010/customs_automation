from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from customs_assistant.misv.bg415a.xml_writer import write_bg415a_draft_xml
from customs_assistant.misv.bg415a.xsd_validator import (
    ROOT_SCHEMA,
    validate_bg415a_xml,
)
from tests.misv.test_bg415a_xml_writer import _declaration

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
INVALID_BG415A_XML = b"""<?xml version='1.0' encoding='UTF-8'?>
<BG415A>
  <Sender>SYN-BG415A-SENDER</Sender>
</BG415A>
"""


def test_bg415a_xsd_validator_accepts_golden_xml() -> None:
    result = validate_bg415a_xml(_golden_xml())

    assert result.valid is True
    assert result.schema_version == "5.07"
    assert result.root_schema == ROOT_SCHEMA
    assert result.message == "Validation: PASS"
    assert result.errors == ()


def test_bg415a_xsd_validator_rejects_invalid_xml() -> None:
    result = validate_bg415a_xml(INVALID_BG415A_XML)

    assert result.valid is False
    assert result.message == "Validation: FAIL"
    assert result.errors


def test_bg415a_xsd_validator_error_contains_line_column_message() -> None:
    result = validate_bg415a_xml(INVALID_BG415A_XML)

    error = result.errors[0]
    assert isinstance(error.line, int)
    assert error.line > 0
    assert isinstance(error.column, int)
    assert error.column >= 0
    assert error.message
    assert error.schema_context


def test_bg415a_xsd_validator_cli_returns_zero_for_valid_xml(tmp_path: Path) -> None:
    xml_path = tmp_path / "BG415A_DRAFT.xml"
    xml_path.write_bytes(_golden_xml())

    completed = _run_validator_cli(xml_path)

    assert completed.returncode == 0
    assert completed.stdout.splitlines() == [
        "Schema: MISV 5.07 / BG415A.xsd",
        "Validation: PASS",
    ]
    assert completed.stderr == ""


def test_bg415a_xsd_validator_cli_returns_nonzero_for_invalid_xml(tmp_path: Path) -> None:
    xml_path = tmp_path / "BG415A_DRAFT.xml"
    xml_path.write_bytes(INVALID_BG415A_XML)

    completed = _run_validator_cli(xml_path)

    assert completed.returncode != 0
    assert "Schema: MISV 5.07 / BG415A.xsd" in completed.stdout
    assert "Validation: FAIL" in completed.stdout
    assert "Line:" in completed.stdout
    assert "Column:" in completed.stdout
    assert "Message:" in completed.stdout


def _golden_xml() -> bytes:
    return write_bg415a_draft_xml(_declaration())


def _run_validator_cli(xml_path: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    python_path = str(SRC_DIR)
    if env.get("PYTHONPATH"):
        python_path = f"{python_path}{os.pathsep}{env['PYTHONPATH']}"
    env["PYTHONPATH"] = python_path
    env["CUSTOMS_USE_MOCK_LLM"] = "true"
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "customs_assistant.misv.bg415a.xsd_validator",
            str(xml_path),
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
