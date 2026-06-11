"""Regression signature parsing for captured demo logs."""

from __future__ import annotations

import re
from pathlib import Path
from re import Pattern

from pydantic import BaseModel, Field


class DemoLogSignature(BaseModel):
    """Known demo-log signature and its regression coverage mapping.

    Args:
        signature_id: Stable identifier for the log signature.
        pattern: Compiled regular expression used to count matching log lines.
        coverage_refs: Test or code areas expected to cover the signature.
        description: Human-readable explanation of the risk.
    """

    signature_id: str
    pattern: Pattern[str]
    coverage_refs: tuple[str, ...] = Field(default_factory=tuple)
    description: str = ""


class DemoLogSignatureReport(BaseModel):
    """Parsed known-signature counts for one demo log.

    Args:
        source: Parsed log source path or label.
        counts: Count of matched log lines by signature id.
        coverage_refs: Regression coverage references by signature id.
    """

    source: str
    counts: dict[str, int] = Field(default_factory=dict)
    coverage_refs: dict[str, tuple[str, ...]] = Field(default_factory=dict)

    @property
    def uncovered_signature_ids(self) -> tuple[str, ...]:
        """Return observed signatures without coverage references.

        Returns:
            Signature ids with one or more matches but no coverage mapping.
        """

        return tuple(
            signature_id
            for signature_id, count in self.counts.items()
            if count > 0 and not self.coverage_refs.get(signature_id)
        )


KNOWN_DEMO_LOG_SIGNATURES: tuple[DemoLogSignature, ...] = (
    DemoLogSignature(
        signature_id="startup_missing_product_master",
        pattern=re.compile(r"Startup diagnostic: product_master: missing"),
        coverage_refs=("tests/test_ops_observability_group4.py::startup_diagnostics",),
        description="Optional product master absence should degrade readiness without blocking startup.",
    ),
    DemoLogSignature(
        signature_id="startup_missing_origin_vector_index",
        pattern=re.compile(r"Startup diagnostic: origin_vector_index: missing"),
        coverage_refs=("tests/test_ops_observability_group4.py::startup_diagnostics",),
        description="Optional origin vector absence should be explicit degraded readiness.",
    ),
    DemoLogSignature(
        signature_id="ecj_zero_result_noise",
        pattern=re.compile(r"Suppressing ECJ candidate|Local ECJ search returned 0 display-grade result"),
        coverage_refs=("src/customs_assistant/classification/ecj_search.py::per_candidate_debug",),
        description="Display-gate zero-result searches should not flood INFO logs.",
    ),
    DemoLogSignature(
        signature_id="taric_measures_http_500",
        pattern=re.compile(
            r'services/goods "HTTP/1\.1 500|Failed to fetch measures for warnings: 500',
            re.IGNORECASE,
        ),
        coverage_refs=("tests/test_ops_observability_group4.py::taric_warning_http_500",),
        description="Live TARIC measure 500s should produce fallback metadata but not fail decisions.",
    ),
    DemoLogSignature(
        signature_id="valuation_incoterm_named_place_blocker",
        pattern=re.compile(r"incoterm_named_place before a filing-ready customs value"),
        coverage_refs=("tests/test_batch_valuation_cascade.py::valuation_input_blockers",),
        description="Valuation blockers should remain structured reviewer-input requirements.",
    ),
)


def parse_demo_log_signatures(log_path: str | Path) -> DemoLogSignatureReport:
    """Parse a demo log and count known failure signatures.

    Args:
        log_path: Path to the captured log file or fixture.

    Returns:
        Signature counts and coverage references.

    Raises:
        OSError: If the log file cannot be read.
    """

    path = Path(log_path)
    text = path.read_text(encoding="utf-8")
    return parse_demo_log_signature_text(text, source=str(path))


def parse_demo_log_signature_text(
    text: str,
    *,
    source: str = "<text>",
) -> DemoLogSignatureReport:
    """Count known failure signatures in log text.

    Args:
        text: Captured log text.
        source: Source label to include in the report.

    Returns:
        Signature counts and coverage references.
    """

    lines = text.splitlines()
    counts: dict[str, int] = {}
    coverage_refs: dict[str, tuple[str, ...]] = {}
    for signature in KNOWN_DEMO_LOG_SIGNATURES:
        counts[signature.signature_id] = sum(1 for line in lines if signature.pattern.search(line))
        coverage_refs[signature.signature_id] = signature.coverage_refs
    return DemoLogSignatureReport(
        source=source,
        counts=counts,
        coverage_refs=coverage_refs,
    )
