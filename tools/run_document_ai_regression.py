"""Run the Document AI packet regression quality gate.

Usage:
    python tools/run_document_ai_regression.py
    python tools/run_document_ai_regression.py --private-fixture-root <private_root>
    python tools/run_document_ai_regression.py --json-report document-ai-quality.json
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
for import_root in (str(REPO_ROOT), str(SRC_ROOT)):
    if import_root not in sys.path:
        sys.path.insert(0, import_root)

from customs_assistant.observability.document_ai_quality import (  # noqa: E402
    DocumentAIQualitySnapshot,
    build_document_ai_quality_snapshot,
)
from customs_assistant.testing.document_ai_packet_diff import (  # noqa: E402
    PacketDiffFailure,
    PacketDiffResult,
    compare_packet_to_contract,
)
from tests.fixtures.document_ai_packet_contract import (  # noqa: E402
    GoldenPacketContract,
    load_golden_packet_contract,
)

PRIVATE_PACKET_FIXTURE_ENV_VAR = "CUSTOMS_PRIVATE_PACKET_FIXTURE_ROOT"
PACKET_CONTRACT_FILENAME = "packet_contract.json"
SAVED_OUTPUT_FILENAMES = (
    "pipeline_output.json",
    "actual_pipeline_output.json",
    "saved_pipeline_output.json",
    "actual_packet_output.json",
)
SMOKE_FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "batch" / "document_ai_contract_smoke"
PYTEST_TARGETS = (
    "tests/test_document_ai_packet_contract.py",
    "tests/test_document_ai_private_packet_regressions.py",
    "tests/test_document_ai_quality_metrics.py",
    "tests/test_document_ai_packet_diff.py",
)


@dataclass(frozen=True)
class PacketRegressionCase:
    """One packet contract paired with a saved actual pipeline-output snapshot."""

    contract: GoldenPacketContract
    contract_path: Path
    actual_output_path: Path | None

    @property
    def packet_id(self) -> str:
        """Return the stable packet identifier used in reports."""

        return self.contract.packet_id


@dataclass(frozen=True)
class DocumentAIRegressionReport:
    """Quality-gate report for synthetic and optional private packet regressions."""

    diff_results: list[PacketDiffResult]
    quality_snapshot: DocumentAIQualitySnapshot
    private_fixture_root: Path | None = None

    @property
    def passed(self) -> bool:
        """Return whether all packet diffs passed."""

        return all(result.passed for result in self.diff_results)

    def format(self) -> str:
        """Return a concise human-readable report with packet-level failures."""

        lines = [
            "Document AI packet regression quality report",
            self.quality_snapshot.human_readable_summary(),
            "",
            "Packet results:",
        ]
        for result in self.diff_results:
            status = "PASS" if result.passed else "FAIL"
            lines.append(f"- {result.packet_id}: {status}")
            for warning in result.warnings:
                lines.append(f"  warning: {warning}")
            for failure in result.failures:
                lines.append(f"  - {_format_failure(result.packet_id, failure)}")

        if self.private_fixture_root is None:
            lines.extend(
                [
                    "",
                    (
                        "Private packet regressions skipped: set "
                        f"{PRIVATE_PACKET_FIXTURE_ENV_VAR} or pass "
                        "--private-fixture-root to run local anonymized packets."
                    ),
                ]
            )
        else:
            lines.extend(
                [
                    "",
                    "Private packet regressions enabled for the configured local root.",
                ]
            )
        return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Run pytest-backed packet regressions and print a quality report."""

    parser = argparse.ArgumentParser(
        description=(
            "Run CI-safe Document AI packet regression tests and print a concise "
            "quality report. Private packet fixtures are opt-in."
        )
    )
    parser.add_argument(
        "--private-fixture-root",
        help=(
            "Optional local root containing anonymized packet_contract.json files. "
            f"Equivalent to setting {PRIVATE_PACKET_FIXTURE_ENV_VAR}."
        ),
    )
    parser.add_argument(
        "--json-report",
        help="Optional path for the machine-readable quality snapshot JSON.",
    )
    args = parser.parse_args(argv)

    env = _test_environment(args.private_fixture_root)
    print(
        _format_command([sys.executable, "-m", "pytest", *PYTEST_TARGETS, "-q"]),
        flush=True,
    )
    pytest_result = subprocess.run(
        [sys.executable, "-m", "pytest", *PYTEST_TARGETS, "-q"],
        cwd=REPO_ROOT,
        env=env,
        check=False,
        text=True,
    )

    report_exit_code = 0
    try:
        report = build_regression_report(_private_fixture_root_from_env(env))
    except Exception as exc:
        print(f"Document AI quality report failed: {exc}", file=sys.stderr)
        report_exit_code = 1
    else:
        print()
        print(report.format())
        if args.json_report:
            _write_json_report(Path(args.json_report), report.quality_snapshot)
            print(f"Quality snapshot JSON written to {args.json_report}")
        if not report.passed:
            report_exit_code = 1

    if pytest_result.returncode != 0:
        return pytest_result.returncode
    return report_exit_code


def build_regression_report(
    private_fixture_root: Path | None = None,
) -> DocumentAIRegressionReport:
    """Build the Document AI quality report from saved packet outputs.

    Args:
        private_fixture_root: Optional local root with anonymized packet
            contract directories. When omitted, only the committed synthetic
            smoke packet is checked.

    Returns:
        A report containing packet diffs and a quality metrics snapshot.
    """

    cases = _discover_packet_regression_cases(SMOKE_FIXTURE_ROOT)
    if private_fixture_root is not None:
        cases.extend(_discover_packet_regression_cases(private_fixture_root))

    diff_results = [_run_packet_regression_case(case) for case in cases]
    return DocumentAIRegressionReport(
        diff_results=diff_results,
        quality_snapshot=build_document_ai_quality_snapshot(diff_results),
        private_fixture_root=private_fixture_root,
    )


def _test_environment(private_fixture_root: str | None) -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("CUSTOMS_USE_MOCK_LLM", "true")
    if private_fixture_root:
        env[PRIVATE_PACKET_FIXTURE_ENV_VAR] = str(_resolve_path(private_fixture_root))
    return env


def _private_fixture_root_from_env(env: dict[str, str]) -> Path | None:
    value = env.get(PRIVATE_PACKET_FIXTURE_ENV_VAR)
    if not value:
        return None
    return _resolve_path(value)


def _discover_packet_regression_cases(root: Path) -> list[PacketRegressionCase]:
    root_path = root.expanduser()
    if not root_path.exists():
        raise FileNotFoundError(f"Packet fixture root does not exist: {root_path}")
    if not root_path.is_dir():
        raise NotADirectoryError(f"Packet fixture root is not a directory: {root_path}")

    contract_paths = sorted(
        root_path.rglob(PACKET_CONTRACT_FILENAME),
        key=lambda path: path.as_posix(),
    )
    if not contract_paths:
        raise FileNotFoundError(
            f"No {PACKET_CONTRACT_FILENAME} files found under {root_path}"
        )

    cases = [
        PacketRegressionCase(
            contract=load_golden_packet_contract(contract_path),
            contract_path=contract_path,
            actual_output_path=_find_saved_output_path(contract_path.parent),
        )
        for contract_path in contract_paths
    ]
    _reject_duplicate_packet_ids(cases)
    return cases


def _run_packet_regression_case(case: PacketRegressionCase) -> PacketDiffResult:
    if case.actual_output_path is None:
        return _missing_actual_output_result(case)
    return compare_packet_to_contract(
        case.contract,
        _load_json_object(case.actual_output_path),
    )


def _find_saved_output_path(packet_dir: Path) -> Path | None:
    for filename in SAVED_OUTPUT_FILENAMES:
        candidate = packet_dir / filename
        if candidate.is_file():
            return candidate
    return None


def _missing_actual_output_result(case: PacketRegressionCase) -> PacketDiffResult:
    filenames = ", ".join(SAVED_OUTPUT_FILENAMES)
    return PacketDiffResult(
        packet_id=case.packet_id,
        passed=False,
        failures=[
            PacketDiffFailure(
                area="export",
                code="actual_output_missing",
                message=(
                    f"export: packet {case.packet_id} is missing saved actual "
                    f"pipeline-output JSON; expected one of {filenames}."
                ),
            )
        ],
        metric_summary={"failure_count": 1, "export_failure_count": 1},
    )


def _reject_duplicate_packet_ids(cases: list[PacketRegressionCase]) -> None:
    seen: set[str] = set()
    duplicates: list[str] = []
    for case in cases:
        if case.packet_id in seen and case.packet_id not in duplicates:
            duplicates.append(case.packet_id)
        seen.add(case.packet_id)
    if duplicates:
        raise ValueError("Duplicate packet IDs: " + ", ".join(duplicates))


def _load_json_object(path: Path) -> dict[str, object]:
    payload: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return cast("dict[str, object]", payload)


def _write_json_report(path: Path, snapshot: DocumentAIQualitySnapshot) -> None:
    resolved = _resolve_path(str(path))
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(snapshot.model_dump_json(indent=2), encoding="utf-8")


def _resolve_path(value: str) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return (Path.cwd() / path).resolve()


def _format_command(command: Sequence[str]) -> str:
    return "Running: " + " ".join(command)


def _format_failure(packet_id: str, failure: PacketDiffFailure) -> str:
    detail_parts = [
        f"document={failure.document_id}" if failure.document_id else "",
        f"field={failure.field_key}" if failure.field_key else "",
        f"line={failure.line_id}" if failure.line_id else "",
        f"issue={failure.issue_id}" if failure.issue_id else "",
    ]
    details = ", ".join(part for part in detail_parts if part)
    suffix = f" ({details})" if details else ""
    return f"{packet_id}: {failure.area}.{failure.code}: {failure.message}{suffix}"


if __name__ == "__main__":
    raise SystemExit(main())
