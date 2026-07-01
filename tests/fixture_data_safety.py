"""Fixture data safety checks for committed test assets."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess

DEFAULT_MAX_FIXTURE_FILE_BYTES = 256 * 1024

DISALLOWED_FIXTURE_EXTENSIONS = frozenset(
    {
        ".jpeg",
        ".jpg",
        ".pdf",
        ".png",
        ".tif",
        ".tiff",
        ".xlsx",
    }
)

TEXT_FIXTURE_EXTENSIONS = frozenset(
    {
        ".json",
        ".jsonl",
        ".log",
        ".md",
        ".py",
        ".toml",
        ".txt",
        ".yaml",
        ".yml",
    }
)

SENSITIVE_TEXT_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "email_address",
        re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9._%+-])"),
        "email-like contact data must be removed or replaced with non-email placeholders",
    ),
    (
        "iban",
        re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b"),
        "IBAN-like bank account data must not be committed in fixtures",
    ),
    (
        "international_phone",
        re.compile(r"(?<![\w])(?:\+|00)\d[\d .()/-]{7,}\d\b"),
        "phone-like contact data must be removed or replaced with non-phone placeholders",
    ),
    (
        "bank_detail_label",
        re.compile(r"\b(?:bank account|routing number|sort code|swift|iban)\b", re.IGNORECASE),
        "bank/payment detail labels indicate fixture data that needs redaction",
    ),
)


@dataclass(frozen=True)
class FixtureSafetyFinding:
    """A single privacy or size problem found in a fixture file."""

    path: str
    rule_id: str
    message: str
    line_number: int | None = None


def tracked_fixture_files(repo_root: Path, fixture_root: str = "tests/fixtures") -> list[Path]:
    """Return fixture files tracked by git under the fixture root."""

    result = subprocess.run(
        ["git", "ls-files", "--", fixture_root],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    return [repo_root / line.strip() for line in result.stdout.splitlines() if line.strip()]


def scan_fixture_files(
    files: Iterable[Path],
    *,
    repo_root: Path,
    max_file_bytes: int = DEFAULT_MAX_FIXTURE_FILE_BYTES,
    allowlisted_paths: Collection[str] = (),
) -> list[FixtureSafetyFinding]:
    """Scan fixture files for committed raw documents, oversized files, and sensitive text."""

    normalized_allowlist = {_normalize_path(path) for path in allowlisted_paths}
    findings: list[FixtureSafetyFinding] = []

    for file_path in files:
        if not file_path.is_file():
            continue

        relative_path = _relative_to_repo(file_path, repo_root)
        if relative_path in normalized_allowlist:
            continue

        suffix = file_path.suffix.lower()
        if suffix in DISALLOWED_FIXTURE_EXTENSIONS:
            findings.append(
                FixtureSafetyFinding(
                    path=relative_path,
                    rule_id="disallowed_fixture_file_type",
                    message=f"raw document-like fixture extension {suffix!r} is not allowed in committed fixtures",
                )
            )

        file_size = file_path.stat().st_size
        if file_size > max_file_bytes:
            findings.append(
                FixtureSafetyFinding(
                    path=relative_path,
                    rule_id="fixture_file_too_large",
                    message=f"fixture file is {file_size} bytes, above the {max_file_bytes} byte limit",
                )
            )

        if _has_pdf_signature(file_path):
            findings.append(
                FixtureSafetyFinding(
                    path=relative_path,
                    rule_id="raw_pdf_signature",
                    message="file begins with a PDF signature and must not be committed as a fixture",
                )
            )

        if suffix in TEXT_FIXTURE_EXTENSIONS:
            findings.extend(_scan_text_fixture(file_path, relative_path))

    return findings


def format_findings(findings: Iterable[FixtureSafetyFinding]) -> str:
    """Format safety findings without echoing sensitive matched values."""

    lines: list[str] = []
    for finding in findings:
        location = finding.path
        if finding.line_number is not None:
            location = f"{location}:{finding.line_number}"
        lines.append(f"{location} [{finding.rule_id}] {finding.message}")
    return "\n".join(lines)


def _scan_text_fixture(file_path: Path, relative_path: str) -> list[FixtureSafetyFinding]:
    try:
        text = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [
            FixtureSafetyFinding(
                path=relative_path,
                rule_id="non_utf8_text_fixture",
                message="text fixture could not be decoded as UTF-8",
            )
        ]

    findings: list[FixtureSafetyFinding] = []
    for rule_id, pattern, message in SENSITIVE_TEXT_PATTERNS:
        match = pattern.search(text)
        if match is None:
            continue
        findings.append(
            FixtureSafetyFinding(
                path=relative_path,
                rule_id=rule_id,
                message=message,
                line_number=text.count("\n", 0, match.start()) + 1,
            )
        )
    return findings


def _has_pdf_signature(file_path: Path) -> bool:
    with file_path.open("rb") as handle:
        return handle.read(5) == b"%PDF-"


def _relative_to_repo(path: Path, repo_root: Path) -> str:
    try:
        return _normalize_path(path.resolve().relative_to(repo_root.resolve()).as_posix())
    except ValueError:
        return _normalize_path(path.as_posix())


def _normalize_path(path: str) -> str:
    return path.replace("\\", "/")
