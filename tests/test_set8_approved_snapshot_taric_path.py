"""SET8-008 approved-snapshot TARIC and duty-path acceptance coverage."""

from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock

import pytest

from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.declaration_classification import (
    approve_declaration_classification,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentType,
    GoodsDeclarationFacts,
    PriorCustomsOutputField,
)
from customs_assistant.batch.document_intelligence.prior_customs_outputs import (
    build_customs_output_variances,
    extract_prior_customs_output,
)
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
)
from customs_assistant.batch.models import BatchJob
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel
from tests.batch_set1_helpers import FakeClassifier

_CHECKED_AT = datetime(2020, 10, 2, 12, tzinfo=UTC)


class _Set8TaricProvider:
    """Return dated synthetic TARIC evidence without a live API call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, date | str | None]] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
        *,
        reference_date: date | str | None = None,
    ) -> DutyResult:
        """Record the legal lookup key and return a versioned fake result."""

        self.calls.append((taric_code, origin_country, reference_date))
        return DutyResult(
            rate=5.5,
            rate_is_final=True,
            source="synthetic_taric_fixture",
            source_version="set8-2020-10-02",
            source_retrieved_at=_CHECKED_AT,
        )


def _fact(key: str, value: object, *, category: DeclarationFactCategory) -> DeclarationFact:
    """Return a source-anchored synthetic declaration fact."""

    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.99,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document="set8-approved-invoice.pdf",
                source_type="commercial_invoice",
                field_path=key,
                excerpt=str(value),
                page_number=1,
                confidence=0.99,
            )
        ],
    )


def _approved_set8_job() -> tuple[BatchJob, DocumentBundle]:
    """Build two approved rows and the immutable EXTRACT-010 handoff state."""

    rows = [
        DeclarationGoodsLine(
            line_id="set8-row-1",
            description=_fact(
                "goods.set8-row-1.description",
                "Phosphoric acid 85% - drums",
                category=DeclarationFactCategory.GOODS,
            ),
            quantity=_fact("goods.set8-row-1.quantity", "13.3", category=DeclarationFactCategory.GOODS),
            unit=_fact("goods.set8-row-1.unit", "MT", category=DeclarationFactCategory.GOODS),
            value=_fact("goods.set8-row-1.value", "10773.00 USD", category=DeclarationFactCategory.GOODS),
            currency=_fact("goods.set8-row-1.currency", "USD", category=DeclarationFactCategory.CURRENCY),
            origin_country=_fact(
                "goods.set8-row-1.origin_country",
                "CN",
                category=DeclarationFactCategory.COUNTRY,
            ),
            source_document_type=DocumentType.COMMERCIAL_INVOICE,
        ),
        DeclarationGoodsLine(
            line_id="set8-row-2",
            description=_fact(
                "goods.set8-row-2.description",
                "Phosphoric acid 85% - IBC",
                category=DeclarationFactCategory.GOODS,
            ),
            quantity=_fact("goods.set8-row-2.quantity", "39.6", category=DeclarationFactCategory.GOODS),
            unit=_fact("goods.set8-row-2.unit", "MT", category=DeclarationFactCategory.GOODS),
            value=_fact("goods.set8-row-2.value", "31086.00 USD", category=DeclarationFactCategory.GOODS),
            currency=_fact("goods.set8-row-2.currency", "USD", category=DeclarationFactCategory.CURRENCY),
            origin_country=_fact(
                "goods.set8-row-2.origin_country",
                "CN",
                category=DeclarationFactCategory.COUNTRY,
            ),
            source_document_type=DocumentType.COMMERCIAL_INVOICE,
        ),
    ]
    bundle = DocumentBundle(
        bundle_id="set8-approved-taric",
        declaration_facts=DeclarationFactBundle(goods=GoodsDeclarationFacts(lines=rows)),
    )
    ledger, command_log = initialize_packet_review_state(
        packet_id=bundle.bundle_id,
        owner_id="set8-reviewer",
        bundle=bundle,
        created_at=datetime(2026, 7, 17, tzinfo=UTC),
    )
    snapshot = ledger.current_snapshot
    ledger = ledger.approve(
        snapshot_id=snapshot.snapshot_id,
        expected_sha256=snapshot.content_sha256,
        actor_id="set8-reviewer",
        owner_id="set8-reviewer",
        reason="Both commercial-invoice rows were reviewed.",
        approved_at=datetime(2026, 7, 17, tzinfo=UTC),
    )
    job = BatchJob(
        job_id=bundle.bundle_id,
        owner_id="set8-reviewer",
        target_market="BG",
        regulatory_effective_date=date(2020, 10, 2),
        customs_procedure="4000",
        preference_claim="none",
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )
    return job, bundle


@pytest.mark.asyncio
async def test_approved_set8_rows_reach_dated_taric_without_fabricating_duty() -> None:
    """Pending classification looks up TARIC as a reviewable candidate, not a filing rate."""

    job, bundle = _approved_set8_job()
    provider = _Set8TaricProvider()
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="2809200010",
            taric_code_formatted="2809.20.00.10",
            description="Synthetic historical phosphoric acid candidate",
            confidence=ConfidenceLevel.HIGH,
            reasoning="Synthetic classifier candidate for reviewer approval.",
        )
    )
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._value_declaration_lines = AsyncMock(return_value=None)

    result = await pipeline.run(
        job=job,
        document_bundle=bundle,
        classifier=classifier,
        taric_risk_provider=provider,
    )

    assert len(result.normalized_lines) == 2
    assert len(result.classification_workbenches) == 2
    assert len(result.taric_enrichments) == 2
    assert {enrichment.status for enrichment in result.taric_enrichments} == {
        "provisional_not_approved"
    }
    assert {line.source_line_id for line in result.normalized_lines} == {"set8-row-1", "set8-row-2"}
    assert all(
        line.approved_snapshot_id == result.approved_snapshot_handoff.snapshot_id for line in result.normalized_lines
    )
    assert {call[:2] for call in provider.calls} == {("2809200010", "CN")}
    assert all(call[2] == date(2020, 10, 2) for call in provider.calls)
    assert len(provider.calls) == 1
    assert all(item.duty_rate is None for item in result.processed_items)
    assert all(item.candidate_duty_rate == 5.5 for item in result.processed_items)
    assert all(item.duty_amount is None for item in result.processed_items)
    assert all(item.duty_treatment_review_required is True for item in result.processed_items)
    assert all("classification.approval" in item.missing_information for item in result.processed_items)


@pytest.mark.asyncio
async def test_explicit_classification_approval_triggers_dated_duty_refresh() -> None:
    """Approval re-runs TARIC lookup and promotes the candidate rate to checked."""

    job, bundle = _approved_set8_job()
    provider = _Set8TaricProvider()
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="2809200010",
            taric_code_formatted="2809.20.00.10",
            description="Synthetic historical phosphoric acid candidate",
            confidence=ConfidenceLevel.HIGH,
            reasoning="Synthetic classifier candidate for reviewer approval.",
        )
    )
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._value_declaration_lines = AsyncMock(return_value=None)
    await pipeline.run(
        job=job,
        document_bundle=bundle,
        classifier=classifier,
        taric_risk_provider=provider,
    )
    assert len(provider.calls) == 1
    assert all(enrichment.status == "provisional_not_approved" for enrichment in job.declaration_taric_enrichments)

    approved = []
    for workbench in job.declaration_classification_workbenches:
        approved.append(
            approve_declaration_classification(
                workbench,
                selected_taric_code="2809200010",
                reviewer="set8-reviewer",
            )
        )
    job.declaration_classification_workbenches = approved
    job.classification_workbenches = list(approved)
    for item in job.items:
        item.classification_candidate_confirmed = True
        item.customs_value = 1000.0
        enrichment = await pipeline.refresh_approved_taric_for_line(
            job=job,
            line_id=item.line_id or "",
            taric_risk_provider=provider,
        )
        assert enrichment is not None
        assert enrichment.status == "checked"
        assert enrichment.measure_source == "synthetic_taric_fixture / set8-2020-10-02"
        assert item.duty_rate == 5.5
        assert item.duty_amount == 55.0
        assert "classification.approval" not in item.missing_information

    assert provider.calls == [
        ("2809200010", "CN", date(2020, 10, 2)),
        ("2809200010", "CN", date(2020, 10, 2)),
        ("2809200010", "CN", date(2020, 10, 2)),
    ]
    assert len(job.declaration_taric_enrichments) == 2


def test_prior_set8_duty_is_a_non_selectable_variance_only() -> None:
    """Document-stated 5.5% and BGN 3,851.17 cannot become current outputs."""

    comparison = extract_prior_customs_output(
        "Duty rate: 5.5%\nDuty paid: BGN 3,851.17",
        filename="set8-prior-payment.pdf",
        document_type=DocumentType.PRIOR_CUSTOMS_CALCULATION,
    )
    assert comparison is not None

    variances = build_customs_output_variances(
        [comparison],
        system_values={
            PriorCustomsOutputField.DUTY_RATE: "not checked",
            PriorCustomsOutputField.DUTY_AMOUNT: "not checked",
        },
    )

    assert [item.field_key for item in variances] == [
        PriorCustomsOutputField.DUTY_RATE,
        PriorCustomsOutputField.DUTY_AMOUNT,
    ]
    assert variances[1].prior_value == "3851.17 BGN"
    assert all(item.selected_value_source == "none" for item in variances)
    assert all(item.prior_selectable is False for item in variances)
