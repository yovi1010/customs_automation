# ruff: noqa: E402
"""Reproduce A.TR evidence not resolving duty treatment in batch pipeline."""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
for path in (ROOT, SRC):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from customs_assistant.batch.decision_pipeline import _apply_duty_treatment_resolution
from customs_assistant.batch.document_intelligence.models import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DocumentBundle,
)
from customs_assistant.batch.duty_treatment import EU_TR_CUSTOMS_UNION_ATR
from customs_assistant.batch.models import BatchJob, OriginEvidenceAttachment, ProcessedLineItem
from customs_assistant.batch.review_queue import ReviewQueueIssue, build_review_queue_rows
from customs_assistant.core.models import ValuationResult


def test_atr_attachment_resolves_zero_duty_without_missing_valuation_label() -> None:
    """A.TR attachment must resolve EU-Turkiye customs-union duty separately from origin."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="decl-line-001",
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        taric_code="3901209000",
        origin_country="DE",
        invoice_value=25712.50,
        customs_value=25712.50,
        currency="EUR",
        origin_evidence_attachments=[
            OriginEvidenceAttachment(
                attachment_id="atr-001",
                filename="ATR.pdf",
                sha256="0" * 64,
                mime_type="application/pdf",
                size_bytes=1024,
                extraction_status="extracted",
                proof_type="A.TR",
                summary_lines=[
                    "A.TR movement/free-circulation evidence; not product-origin proof."
                ],
                source_text_excerpt="A.TR movement certificate",
                applied_to_row_indices=[0],
            )
        ],
    )
    valuation = ValuationResult(
        transaction_value=Decimal("25712.50"),
        currency="EUR",
        customs_value=Decimal("25712.50"),
        valuation_method="Method A - Transaction Value",
        duty_rate=None,
        duty_amount=None,
    )

    _apply_duty_treatment_resolution(
        item,
        valuation,
        job=BatchJob(job_id="atr-duty-repro", invoice_date=date(2026, 6, 20)),
        bundle=DocumentBundle(
            declaration_facts=DeclarationFactBundle(
                countries=CountryDeclarationFacts(
                    dispatch_country=DeclarationFact(
                        key="country.dispatch_country",
                        category=DeclarationFactCategory.COUNTRY,
                        value="Turkiye",
                    )
                )
            )
        ),
    )
    row = build_review_queue_rows([item])[0]

    assert item.duty_rate == 0.0
    assert item.duty_amount == 0.0
    assert item.duty_treatment_basis == EU_TR_CUSTOMS_UNION_ATR
    assert item.duty_treatment_review_required is False
    assert "duty_treatment_review" not in item.missing_information
    assert ReviewQueueIssue.MISSING_VALUATION_DATA not in row.issue_keys


if __name__ == "__main__":
    test_atr_attachment_resolves_zero_duty_without_missing_valuation_label()
