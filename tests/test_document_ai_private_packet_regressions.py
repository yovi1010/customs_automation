"""Local/private Document AI packet regression runner contract."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from customs_assistant.testing.document_ai_packet_diff import (
    PacketDiffFailure,
    PacketDiffResult,
    compare_packet_to_contract,
)
from tests.fixtures.document_ai_packet_contract import (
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
FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "batch" / "document_ai_contract_smoke"
SMOKE_CONTRACT_PATH = FIXTURE_ROOT / PACKET_CONTRACT_FILENAME
SMOKE_OUTPUT_PATH = FIXTURE_ROOT / "pipeline_output.json"


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Parametrize private packet regressions from the optional local root."""

    if "private_packet_case" not in metafunc.fixturenames:
        return

    root = os.environ.get(PRIVATE_PACKET_FIXTURE_ENV_VAR)
    if not root:
        metafunc.parametrize(
            "private_packet_case",
            [
                pytest.param(
                    None,
                    marks=pytest.mark.skip(reason=_private_packet_skip_reason()),
                )
            ],
            ids=["private-root-unset"],
        )
        return

    try:
        cases: list[_PacketRegressionCase | Exception | None] = (
            _discover_packet_regression_cases(Path(root).expanduser())
        )
        ids = [case.packet_id for case in cases if isinstance(case, _PacketRegressionCase)]
    except Exception as exc:
        cases = [exc]
        ids = ["private-discovery-error"]

    metafunc.parametrize("private_packet_case", cases, ids=ids)


@dataclass(frozen=True)
class _PacketRegressionCase:
    """One packet contract and its saved actual pipeline-output snapshot."""

    contract: GoldenPacketContract
    contract_path: Path
    actual_output_path: Path | None

    @property
    def packet_id(self) -> str:
        """Return the stable packet identifier used in reports."""

        return self.contract.packet_id


@dataclass(frozen=True)
class _PacketRegressionCaseResult:
    """Diff result for one packet regression case."""

    case: _PacketRegressionCase
    diff: PacketDiffResult

    @property
    def passed(self) -> bool:
        """Return whether this packet regression passed."""

        return self.diff.passed


@dataclass(frozen=True)
class _PacketRegressionSummary:
    """Aggregated packet regression result with human-readable formatting."""

    results: list[_PacketRegressionCaseResult]

    @property
    def passed(self) -> bool:
        """Return whether every packet regression passed."""

        return all(result.passed for result in self.results)

    def format(self) -> str:
        """Format per-packet pass/fail and field-level differences."""

        lines = ["Document AI packet regression results:"]
        for result in self.results:
            status = "PASS" if result.passed else "FAIL"
            lines.append(f"- {result.case.packet_id}: {status}")
            lines.append(f"  contract: {result.case.contract_path}")
            if result.case.actual_output_path is not None:
                lines.append(f"  actual: {result.case.actual_output_path}")
            for warning in result.diff.warnings:
                lines.append(f"  warning: {warning}")
            for failure in result.diff.failures:
                lines.append(f"  - {_format_failure(failure)}")
        return "\n".join(lines)


def test_synthetic_smoke_packet_regression_runs_against_saved_output() -> None:
    """The repo-local synthetic packet always exercises the regression path."""

    summary = _run_packet_regression_cases(_discover_packet_regression_cases(FIXTURE_ROOT))

    assert summary.passed, summary.format()
    assert [result.case.packet_id for result in summary.results] == [
        "document_ai_contract_smoke"
    ]
    assert "document_ai_contract_smoke: PASS" in summary.format()


def test_private_packet_fixture_root_unset_skips_clearly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Private packet regressions are skipped by default when no local root is set."""

    monkeypatch.delenv(PRIVATE_PACKET_FIXTURE_ENV_VAR, raising=False)

    with pytest.raises(pytest.skip.Exception) as exc_info:
        _private_packet_fixture_root_from_env()

    message = str(exc_info.value)
    assert PRIVATE_PACKET_FIXTURE_ENV_VAR in message
    assert "local/private Document AI packet regressions" in message


def test_loading_multiple_private_packet_contracts_from_temp_dir(tmp_path: Path) -> None:
    """A local private root can contain multiple packet contracts."""

    _write_packet_case(tmp_path, packet_id="private_packet_a")
    _write_packet_case(
        tmp_path,
        packet_id="private_packet_b",
        output_filename="actual_pipeline_output.json",
    )

    cases = _discover_packet_regression_cases(tmp_path)
    summary = _run_packet_regression_cases(cases)

    assert [case.packet_id for case in cases] == [
        "private_packet_a",
        "private_packet_b",
    ]
    assert summary.passed, summary.format()
    assert "private_packet_a: PASS" in summary.format()
    assert "private_packet_b: PASS" in summary.format()


def test_failure_summary_includes_packet_id_and_field_difference(tmp_path: Path) -> None:
    """Diff failures include packet ID plus field-level mismatch details."""

    _write_packet_case(
        tmp_path,
        packet_id="private_packet_bad_field",
        field_value_override="SYN-WRONG",
    )

    summary = _run_packet_regression_cases(_discover_packet_regression_cases(tmp_path))
    formatted = summary.format()

    assert summary.passed is False
    assert "private_packet_bad_field: FAIL" in formatted
    assert "extraction.field_value_mismatch" in formatted
    assert "field=invoice.invoice_number" in formatted
    assert "expected SYN-DAI-001 but got SYN-WRONG" in formatted


def test_private_packet_regression_from_env(
    private_packet_case: _PacketRegressionCase | Exception | None,
) -> None:
    """Run each local private packet contract as a distinct regression case."""

    if isinstance(private_packet_case, Exception):
        raise AssertionError(
            "Failed to discover private Document AI packet regressions from "
            f"{PRIVATE_PACKET_FIXTURE_ENV_VAR}: {private_packet_case}"
        ) from private_packet_case
    assert private_packet_case is not None

    summary = _run_packet_regression_cases([private_packet_case])

    assert summary.passed, summary.format()


def _private_packet_fixture_root_from_env() -> Path:
    root = os.environ.get(PRIVATE_PACKET_FIXTURE_ENV_VAR)
    if not root:
        pytest.skip(_private_packet_skip_reason())
    return Path(root).expanduser()


def _private_packet_skip_reason() -> str:
    return (
        f"Set {PRIVATE_PACKET_FIXTURE_ENV_VAR} to run local/private "
        "Document AI packet regressions."
    )


def _discover_packet_regression_cases(root: Path) -> list[_PacketRegressionCase]:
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
        _PacketRegressionCase(
            contract=load_golden_packet_contract(contract_path),
            contract_path=contract_path,
            actual_output_path=_find_saved_output_path(contract_path.parent),
        )
        for contract_path in contract_paths
    ]
    _reject_duplicate_packet_ids(cases)
    return cases


def _run_packet_regression_cases(
    cases: list[_PacketRegressionCase],
) -> _PacketRegressionSummary:
    results: list[_PacketRegressionCaseResult] = []
    for case in cases:
        if case.actual_output_path is None:
            diff = _missing_actual_output_result(case)
        else:
            diff = compare_packet_to_contract(
                case.contract,
                _load_json_object(case.actual_output_path),
            )
        results.append(_PacketRegressionCaseResult(case=case, diff=diff))
    return _PacketRegressionSummary(results=results)


def _find_saved_output_path(packet_dir: Path) -> Path | None:
    for filename in SAVED_OUTPUT_FILENAMES:
        candidate = packet_dir / filename
        if candidate.is_file():
            return candidate
    return None


def _missing_actual_output_result(case: _PacketRegressionCase) -> PacketDiffResult:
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
                    f"pipeline-output JSON; expected one of {filenames} in "
                    f"{case.contract_path.parent}."
                ),
            )
        ],
        metric_summary={"failure_count": 1, "export_failure_count": 1},
    )


def _reject_duplicate_packet_ids(cases: list[_PacketRegressionCase]) -> None:
    seen: set[str] = set()
    duplicates: list[str] = []
    for case in cases:
        if case.packet_id in seen and case.packet_id not in duplicates:
            duplicates.append(case.packet_id)
        seen.add(case.packet_id)
    if duplicates:
        raise ValueError("Duplicate packet IDs: " + ", ".join(duplicates))


def _format_failure(failure: PacketDiffFailure) -> str:
    detail_parts = [
        f"document={failure.document_id}" if failure.document_id else "",
        f"field={failure.field_key}" if failure.field_key else "",
        f"line={failure.line_id}" if failure.line_id else "",
        f"issue={failure.issue_id}" if failure.issue_id else "",
    ]
    details = ", ".join(part for part in detail_parts if part)
    suffix = f" ({details})" if details else ""
    return f"{failure.area}.{failure.code}: {failure.message}{suffix}"


def _load_json_object(path: Path) -> dict[str, object]:
    payload: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return cast("dict[str, object]", payload)


def _write_packet_case(
    root: Path,
    *,
    packet_id: str,
    output_filename: str = "pipeline_output.json",
    field_value_override: str | None = None,
) -> None:
    packet_dir = root / packet_id
    packet_dir.mkdir(parents=True)

    contract_payload = _load_json_object(SMOKE_CONTRACT_PATH)
    contract_payload["packet_id"] = packet_id
    contract_payload["source_safety"] = "local_private"
    (packet_dir / PACKET_CONTRACT_FILENAME).write_text(
        json.dumps(contract_payload, indent=2, sort_keys=True),
        encoding="utf-8",
    )

    actual_payload = _load_json_object(SMOKE_OUTPUT_PATH)
    actual_payload["packet_id"] = packet_id
    if field_value_override is not None:
        fields = actual_payload["fields"]
        assert isinstance(fields, list)
        first_field = fields[0]
        assert isinstance(first_field, dict)
        first_field["value"] = field_value_override
    (packet_dir / output_filename).write_text(
        json.dumps(actual_payload, indent=2, sort_keys=True),
        encoding="utf-8",
    )
