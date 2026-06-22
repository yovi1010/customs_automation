# ruff: noqa: E402
"""Reproduce the SET_1 audit gaps from the 2026-06-22 batch run.

Run with:
    python tests/reproductions/repro_set1_audit_gap_remediation.py
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
for path in (ROOT, SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactCategory,
)
from customs_assistant.batch.duty_treatment import EU_TR_CUSTOMS_UNION_ATR
from customs_assistant.batch.models import BatchJob
from tests.test_set1_hardened_document_bundle_regression import (
    _FixedValuationProvider,
    _Set1ExpansionProvider,
    _UnsafePipeClassifier,
    _enriched_set1_bundle,
)


class _CaptureHandler(logging.Handler):
    """Capture formatted log messages for reproduction assertions."""

    def __init__(self) -> None:
        """Initialize an empty message buffer."""

        super().__init__(level=logging.INFO)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Append one formatted log message."""

        self.messages.append(record.getMessage())


async def main() -> None:
    """Run the SET_1 deterministic batch path and assert remediated outcomes."""

    bundle = _enriched_set1_bundle()
    bundle.declaration_facts.countries.dispatch_country = DeclarationFact(
        key="country.dispatch_country",
        category=DeclarationFactCategory.COUNTRY,
        value="Turkiye",
        label="Country of dispatch",
        confidence=0.9,
    )

    capture = _CaptureHandler()
    classification_logger = logging.getLogger(
        "customs_assistant.batch.declaration_classification"
    )
    previous_level = classification_logger.level
    classification_logger.setLevel(logging.INFO)
    classification_logger.addHandler(capture)
    try:
        result = await BatchDecisionPipeline().run(
            job=BatchJob(job_id="set1-audit-repro"),
            document_bundle=bundle,
            classifier=_UnsafePipeClassifier(),
            document_code_expansion_provider=_Set1ExpansionProvider(),
            valuation_provider=_FixedValuationProvider(),
        )
    finally:
        classification_logger.removeHandler(capture)
        classification_logger.setLevel(previous_level)

    item = result.processed_items[0]
    line = result.normalized_lines[0]
    evidence = line.classification_evidence
    assert evidence is not None
    assert {code.normalized_code for code in evidence.document_hs_codes} >= {"39012090"}
    assert any(
        "classification.normalized_line_id line_id=decl-line-001 document_hs_cn_codes=39012090"
        in message
        for message in capture.messages
    )
    assert item.taric_code == "3901209000"
    assert item.origin_country == "DE"
    assert item.customs_value == 25712.50
    assert item.duty_treatment_basis == EU_TR_CUSTOMS_UNION_ATR
    assert item.duty_rate == 0.0
    assert item.duty_amount == 0.0
    assert item.duty_treatment_review_required is False

    synthesis = result.synthesis.line_summaries[0]
    joined = "\n".join(
        [
            synthesis.origin_summary,
            synthesis.valuation_summary,
            *[
                f"{entry.fact_key}: {entry.value} {entry.note}"
                for entry in synthesis.evidence_table
            ],
        ]
    )
    assert "39012090" in joined
    assert "Germany / DE" in joined
    assert "EU-Turkiye customs union" in joined
    assert "0%" in joined
    assert "A.TR" in joined and "not product-origin proof" in joined


if __name__ == "__main__":
    asyncio.run(main())
