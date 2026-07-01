"""Safety checks for committed customs fixture data."""

from __future__ import annotations

from pathlib import Path
import subprocess

from tests.fixture_data_safety import (
    DEFAULT_MAX_FIXTURE_FILE_BYTES,
    format_findings,
    scan_fixture_files,
    tracked_fixture_files,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_committed_fixture_tree_has_no_raw_documents_or_sensitive_values() -> None:
    """Committed fixtures must stay text-based, small, and redacted."""

    fixture_files = tracked_fixture_files(REPO_ROOT)

    assert fixture_files, "expected git-tracked files under tests/fixtures"
    findings = scan_fixture_files(fixture_files, repo_root=REPO_ROOT)
    assert findings == [], format_findings(findings)


def test_private_fixture_paths_are_ignored_by_git() -> None:
    """Local raw or anonymized packet workspaces must remain untracked by default."""

    paths = [
        "tests/fixtures/customer_packet.pdf",
        "tests/fixtures/private_packets/customer_packet.pdf",
        "tests/fixtures/batch/private_packets/customer_packet.pdf",
        "tests/fixtures/batch/local_private/customer_packet.pdf",
        "tests/fixtures/batch/example_packet/raw_documents/customer_packet.pdf",
    ]

    for path in paths:
        result = subprocess.run(
            ["git", "check-ignore", "-q", "--", path],
            cwd=REPO_ROOT,
        )
        assert result.returncode == 0, f"{path} must be ignored by git"


def test_redaction_guard_flags_fake_pdf_in_fixture_tree(tmp_path: Path) -> None:
    """A raw PDF-like file is rejected even when it is only a tiny test asset."""

    fixture_file = tmp_path / "tests" / "fixtures" / "batch" / "raw_packet.pdf"
    fixture_file.parent.mkdir(parents=True)
    fixture_file.write_bytes(b"%PDF-1.7\nsynthetic test payload")

    findings = scan_fixture_files([fixture_file], repo_root=tmp_path)

    assert {finding.rule_id for finding in findings} >= {
        "disallowed_fixture_file_type",
        "raw_pdf_signature",
    }


def test_redaction_guard_flags_large_fixture_unless_allowlisted(tmp_path: Path) -> None:
    """Large fixtures require an explicit path allowlist entry."""

    fixture_file = tmp_path / "tests" / "fixtures" / "batch" / "large_synthetic.json"
    fixture_file.parent.mkdir(parents=True)
    fixture_file.write_text("x" * (DEFAULT_MAX_FIXTURE_FILE_BYTES + 1), encoding="utf-8")

    findings = scan_fixture_files([fixture_file], repo_root=tmp_path)
    allowlisted_findings = scan_fixture_files(
        [fixture_file],
        repo_root=tmp_path,
        allowlisted_paths={"tests/fixtures/batch/large_synthetic.json"},
    )

    assert [finding.rule_id for finding in findings] == ["fixture_file_too_large"]
    assert allowlisted_findings == []


def test_redaction_guard_allows_small_synthetic_json_fixture(tmp_path: Path) -> None:
    """Safe synthetic JSON fixtures should not need special handling."""

    fixture_file = tmp_path / "tests" / "fixtures" / "batch" / "packet_contract.json"
    fixture_file.parent.mkdir(parents=True)
    fixture_file.write_text(
        """{
  "packet_id": "synthetic_packet_ready",
  "source_safety": "synthetic",
  "expected_documents": [],
  "expected_lines": []
}
""",
        encoding="utf-8",
    )

    findings = scan_fixture_files([fixture_file], repo_root=tmp_path)

    assert findings == []


def test_redaction_guard_flags_high_confidence_sensitive_text(tmp_path: Path) -> None:
    """Obvious contact and bank identifiers must be removed from fixture text."""

    fixture_file = tmp_path / "tests" / "fixtures" / "batch" / "unsafe_packet.json"
    fixture_file.parent.mkdir(parents=True)
    fixture_file.write_text(
        """{
  "contact": "broker@example.com",
  "payment": "IBAN DE89370400440532013000"
}
""",
        encoding="utf-8",
    )

    findings = scan_fixture_files([fixture_file], repo_root=tmp_path)

    assert {finding.rule_id for finding in findings} >= {"email_address", "iban", "bank_detail_label"}
