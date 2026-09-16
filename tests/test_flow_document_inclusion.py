"""Regression coverage for reviewer-controlled document inclusion."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.routes.batch_review_surface import append_packet_review_command
from customs_assistant.batch import decision_pipeline as pipeline_module
from customs_assistant.batch.declaration_lines import DeclarationLineNormalizationResult
from customs_assistant.batch.decision_pipeline import BatchDecisionPipeline
from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityGraphLink,
    GraphEntity,
    GraphEntityType,
    LinkDecision,
)
from customs_assistant.batch.document_intelligence.models import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsDeclarationFacts,
)
from customs_assistant.batch.document_intelligence.review_commands import ReviewCommandType
from customs_assistant.batch.document_intelligence.review_state import (
    initialize_packet_review_state,
    project_reviewed_packet,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    ReviewedDocumentInclusionDecision,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.domain_dossiers import build_snapshot_bound_domain_dossiers
from customs_assistant.batch.document_intelligence.packet_comparison import (
    build_packet_comparison_matrix,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyReviewer,
)
from customs_assistant.batch.models import BatchJob


NOW = datetime(2026, 9, 9, tzinfo=UTC)


def _fact(
    key: str,
    category: DeclarationFactCategory,
    value: str,
    *,
    source_id: str,
    source_document: str,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                source_document_id=source_id,
                field_path=key,
                page_number=1,
            )
        ],
    )


def _bundle() -> DocumentBundle:
    """Return primary evidence plus one unknown supporting source conflict."""

    return DocumentBundle(
        bundle_id="packet-inclusion",
        documents=[
            DocumentRecord(
                document_id="invoice-1",
                filename="invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                page_range=[1],
            ),
            DocumentRecord(
                document_id="support-1",
                filename="support.pdf",
                document_type=DocumentType.PACKING_LIST,
                role=DocumentRole.UNKNOWN,
                page_range=[1],
            ),
        ],
        primary_goods_document="invoice.pdf",
        primary_goods_document_id="invoice-1",
        declaration_facts=DeclarationFactBundle(
            countries=CountryDeclarationFacts(
                origin_country=_fact(
                    "country.origin_country",
                    DeclarationFactCategory.COUNTRY,
                    "DE",
                    source_id="invoice-1",
                    source_document="invoice.pdf",
                )
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    DeclarationGoodsLine(
                        line_id="line-1",
                        description=_fact(
                            "goods.description",
                            DeclarationFactCategory.GOODS,
                            "Synthetic bolts",
                            source_id="invoice-1",
                            source_document="invoice.pdf",
                        ),
                    )
                ]
            ),
            alternatives=[
                _fact(
                    "country.origin_country",
                    DeclarationFactCategory.COUNTRY,
                    "CN",
                    source_id="support-1",
                    source_document="support.pdf",
                )
            ],
        ),
    )


def _job(bundle: DocumentBundle) -> BatchJob:
    ledger, command_log = initialize_packet_review_state(
        packet_id=bundle.bundle_id,
        owner_id="owner-1",
        bundle=bundle,
        created_at=NOW,
    )
    return BatchJob(
        job_id=bundle.bundle_id,
        owner_id="owner-1",
        document_bundle=bundle,
        packet_snapshot_ledger=ledger,
        packet_review_command_log=command_log,
    )


def _comparison(job: BatchJob):
    """Build the same effective comparison input used by the diffs surface."""

    snapshot = job.packet_snapshot_ledger.current_snapshot
    effective = project_reviewed_packet(job.document_bundle, snapshot)
    return build_packet_comparison_matrix(
        effective,
        consistency_report=PacketConsistencyReviewer().review(effective),
    )


@pytest.mark.asyncio
async def test_ignored_unknown_source_stops_affecting_comparison_and_pipeline_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ignored immutable source is absent from effective reviewer input only."""

    bundle = _bundle()
    job = _job(bundle)
    captured_alternative_values: list[tuple[str, ...]] = []

    def capture_normalization(facts: DeclarationFactBundle, **_kwargs: object) -> DeclarationLineNormalizationResult:
        captured_alternative_values.append(tuple(str(fact.value) for fact in facts.alternatives))
        return DeclarationLineNormalizationResult()

    monkeypatch.setattr(pipeline_module, "normalize_declaration_lines", capture_normalization)

    before = _comparison(job)
    before_origin = next(field for field in before.fields if field.field_key == "country.origin_country")
    assert before_origin.status.value == "mismatch"
    await BatchDecisionPipeline().run(job=job, document_bundle=bundle)
    assert captured_alternative_values == [("CN",)]

    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.CONFIRM_DOCUMENT,
        target_id="support-1",
        reason="synthetic unknown source is unrelated",
        field_key="document.role",
        after_value="ignore",
        idempotency_key="document-inclusion:support-1:ignore:0",
    )
    snapshot = job.packet_snapshot_ledger.current_snapshot
    assert snapshot.reviewed_document_inclusions == (
        ReviewedDocumentInclusionDecision(
            document_id="support-1",
            included=False,
            actor_id="reviewer-1",
            reason="synthetic unknown source is unrelated",
            command_id=job.packet_review_command_log.commands[-1].command_id,
        ),
    )

    effective = project_reviewed_packet(bundle, snapshot)
    assert [record.document_id for record in effective.documents] == ["invoice-1"]
    assert effective.declaration_facts.alternatives == []
    assert len(bundle.documents) == 2
    assert bundle.declaration_facts.alternatives[0].value == "CN"

    after = _comparison(job)
    after_origin = next(field for field in after.fields if field.field_key == "country.origin_country")
    assert after_origin.status.value == "match"
    await BatchDecisionPipeline().run(job=job, document_bundle=bundle)
    assert captured_alternative_values == [("CN",), ()]


def test_inclusion_choice_is_exact_scope_idempotent_and_allows_change_back() -> None:
    """Retries do not append, while a later include/exclude change does."""

    job = _job(_bundle())
    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.CONFIRM_DOCUMENT,
        target_id="support-1",
        reason="synthetic unrelated source",
        field_key="document.role",
        after_value="ignore",
        idempotency_key="document-inclusion:support-1:ignore:0",
    )
    assert not append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=1,
        command_type=ReviewCommandType.CONFIRM_DOCUMENT,
        target_id="support-1",
        reason="synthetic unrelated source",
        field_key="document.role",
        after_value="ignore",
        idempotency_key="document-inclusion:support-1:ignore:1",
    )
    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=1,
        command_type=ReviewCommandType.CONFIRM_DOCUMENT,
        target_id="support-1",
        reason="synthetic source retained for review",
        field_key="document.role",
        after_value="support",
        idempotency_key="document-inclusion:support-1:support:1",
    )
    reintroduced = project_reviewed_packet(
        job.document_bundle,
        job.packet_snapshot_ledger.current_snapshot,
    )
    assert [record.document_id for record in reintroduced.documents] == ["invoice-1", "support-1"]
    assert reintroduced.documents[1].role is DocumentRole.UNKNOWN
    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=2,
        command_type=ReviewCommandType.CONFIRM_DOCUMENT,
        target_id="support-1",
        reason="synthetic source remains unrelated",
        field_key="document.role",
        after_value="ignore",
        idempotency_key="document-inclusion:support-1:ignore:2",
    )
    assert len(job.packet_review_command_log.commands) == 3
    assert job.packet_snapshot_ledger.current_snapshot.reviewed_document_inclusions[0].included is False

    with pytest.raises(ValueError, match="unknown packet document or segment"):
        append_packet_review_command(
            job,
            actor_id="reviewer-1",
            expected_revision=3,
            command_type=ReviewCommandType.CONFIRM_DOCUMENT,
            target_id="other-owner-document",
            reason="synthetic owner-scope check",
            field_key="document.role",
            after_value="support",
            idempotency_key="document-inclusion:other-owner-document:support:3",
        )


def test_exclusion_is_scoped_to_one_immutable_segment_not_its_filename_sibling() -> None:
    """A same-filename segment stays eligible unless its own immutable ID is chosen."""

    bundle = _bundle()
    bundle.documents.append(
        DocumentRecord(
            document_id="support-2",
            segment_id="support-2",
            filename="support.pdf",
            document_type=DocumentType.PACKING_LIST,
            role=DocumentRole.UNKNOWN,
            page_range=[2],
        )
    )
    job = _job(bundle)
    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.CONFIRM_DOCUMENT,
        target_id="support-1",
        reason="synthetic first segment is unrelated",
        field_key="document.role",
        after_value="ignore",
        idempotency_key="document-inclusion:support-1:ignore:0",
    )

    effective = project_reviewed_packet(bundle, job.packet_snapshot_ledger.current_snapshot)

    assert [record.document_id for record in effective.documents] == ["invoice-1", "support-2"]


def test_excluded_sole_goods_source_stays_empty_and_exposes_a_review_gap() -> None:
    """Exclusion may leave no goods; it must not manufacture a replacement row."""

    bundle = _bundle()
    bundle.documents = [bundle.documents[1]]
    bundle.primary_goods_document = None
    bundle.primary_goods_document_id = None
    support_fact = _fact(
        "goods.description",
        DeclarationFactCategory.GOODS,
        "Synthetic source-only goods",
        source_id="support-1",
        source_document="support.pdf",
    )
    bundle.declaration_facts.goods.lines = [
        DeclarationGoodsLine(line_id="support-line", description=support_fact)
    ]
    bundle.declaration_facts.countries.origin_country = _fact(
        "country.origin_country",
        DeclarationFactCategory.COUNTRY,
        "CN",
        source_id="support-1",
        source_document="support.pdf",
    )
    bundle.declaration_facts.alternatives = []
    job = _job(bundle)
    assert append_packet_review_command(
        job,
        actor_id="reviewer-1",
        expected_revision=0,
        command_type=ReviewCommandType.CONFIRM_DOCUMENT,
        target_id="support-1",
        reason="synthetic source-only document is unrelated",
        field_key="document.role",
        after_value="ignore",
        idempotency_key="document-inclusion:support-1:ignore:0",
    )

    effective = project_reviewed_packet(bundle, job.packet_snapshot_ledger.current_snapshot)

    assert effective.declaration_facts.goods.lines == []
    assert effective.declaration_facts.countries.origin_country is None
    assert "source_only_evidence_gap:goods.source" in effective.missing_information
    assert bundle.declaration_facts.goods.lines[0].description.value == "Synthetic source-only goods"


def test_reviewer_correction_remains_visible_with_its_excluded_source_gap() -> None:
    """An explicit correction survives exclusion but carries a reviewable gap."""

    bundle = _bundle()
    bundle.documents = [bundle.documents[1]]
    bundle.primary_goods_document = None
    bundle.primary_goods_document_id = None
    bundle.declaration_facts.countries.origin_country = _fact(
        "country.origin_country",
        DeclarationFactCategory.COUNTRY,
        "CN",
        source_id="support-1",
        source_document="support.pdf",
    )
    bundle.declaration_facts.alternatives = []
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="manual-correction-with-source-gap",
        packet_id="packet-inclusion",
        owner_id="owner-1",
        revision=1,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=1,
        reviewed_values={"country.origin_country": "DE"},
        reviewed_document_inclusions=(
            ReviewedDocumentInclusionDecision(
                document_id="support-1",
                included=False,
                actor_id="reviewer-1",
                reason="synthetic source is unrelated",
                command_id="review:support-1",
            ),
        ),
        actor_id="reviewer-1",
        created_at=NOW,
    )

    effective = project_reviewed_packet(bundle, snapshot)

    assert effective.declaration_facts.countries.origin_country.value == "DE"
    assert "source_only_evidence_gap:country.origin_country" in effective.missing_information
    assert any(
        warning.field_key == "country.origin_country"
        for warning in effective.declaration_facts.missing_source_warnings
    )
    assert bundle.declaration_facts.countries.origin_country.value == "CN"


def test_snapshot_bound_dossiers_do_not_consume_excluded_document_links() -> None:
    """Supporting inclusion never promotes an excluded link into a domain dossier."""

    source_entity = GraphEntity(
        entity_id="support-entity",
        entity_type=GraphEntityType.DOCUMENT,
        source_document_id="support-1",
    )
    line_entity = GraphEntity(entity_id="line-1", entity_type=GraphEntityType.LINE)
    link = EntityGraphLink(
        link_id="support-origin-link",
        source_entity_id="support-entity",
        target_entity_id="line-1",
        link_type="supports_origin",
        observation_ids=("obs-support",),
        confidence=1,
        decision=LinkDecision.APPROVED,
        usable_for=("origin",),
    )
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="dossier-inclusion",
        packet_id="packet-inclusion",
        owner_id="owner-1",
        revision=1,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=1,
        reviewed_values={"origin.line-1.country_marking": "CN"},
        reviewed_entities=(source_entity, line_entity),
        reviewed_links=(link,),
        reviewed_document_inclusions=(
            ReviewedDocumentInclusionDecision(
                document_id="support-1",
                included=False,
                actor_id="reviewer-1",
                reason="synthetic source is unrelated",
                command_id="review:support-1",
            ),
        ),
        actor_id="reviewer-1",
        created_at=NOW,
    )

    dossiers = build_snapshot_bound_domain_dossiers(
        snapshot=snapshot,
        bundle=_bundle(),
        line_ids=["line-1"],
    )

    assert dossiers.origin.approved_links == ()
