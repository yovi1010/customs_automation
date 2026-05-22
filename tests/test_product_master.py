"""Tests for SPR-033 product master and decision history contracts."""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from customs_assistant.core.models import ConfidenceLevel
from customs_assistant.core.product_master import (
    ProductClassificationDecision,
    ProductEvidenceAttachment,
    ProductIdentifier,
    ProductMasterNotFoundError,
    ProductMasterRecord,
    ProductMasterRepository,
    ProductOriginDetermination,
    ProductValidityPeriod,
    ProductValuationNote,
    ReviewerSignoffReference,
)


def test_product_master_record_selects_current_decisions_by_validity() -> None:
    """Product contracts retain prior decisions while exposing active decisions."""

    prior_classification = ProductClassificationDecision(
        decision_id="cls-prior",
        taric_code="8504403000",
        description="Static converters",
        status="superseded",
        validity=ProductValidityPeriod(
            valid_from=date(2024, 1, 1),
            valid_to=date(2024, 12, 31),
        ),
    )
    current_classification = ProductClassificationDecision(
        decision_id="cls-current",
        taric_code="8504409090",
        description="Power supply unit",
        confidence=ConfidenceLevel.HIGH,
        validity=ProductValidityPeriod(valid_from=date(2025, 1, 1)),
    )
    current_origin = ProductOriginDetermination(
        decision_id="orig-current",
        country_of_origin="VN",
        target_market="EU",
        trade_agreement="eu_vietnam",
        preference_status="preferential",
        validity=ProductValidityPeriod(valid_from=date(2025, 1, 1)),
    )
    valuation_note = ProductValuationNote(
        decision_id="val-current",
        basis_type="transaction_value",
        incoterm="FOB",
        customs_value_basis="Invoice value plus freight to EU border.",
        validity=ProductValidityPeriod(valid_from=date(2025, 1, 1)),
    )

    record = ProductMasterRecord(
        product_id="prod-psu",
        sku="PSU-001",
        display_name="Power supply unit",
        description="AC/DC power supply for industrial control cabinet.",
        classifications=[prior_classification, current_classification],
        origin_determinations=[current_origin],
        valuation_notes=[valuation_note],
    )

    assert record.current_classification(date(2024, 6, 1)) is None
    assert record.current_classification(date(2026, 1, 1)) == current_classification
    assert record.current_origin(date(2026, 1, 1)) == current_origin
    assert record.current_valuation_note(date(2026, 1, 1)) == valuation_note


def test_product_master_contract_rejects_duplicate_decision_ids() -> None:
    """Product records reject duplicate stable identifiers and decisions."""

    decision = ProductClassificationDecision(
        decision_id="cls-dup",
        taric_code="8504403000",
        description="Static converters",
    )

    with pytest.raises(ValueError, match="duplicate classification decision id"):
        ProductMasterRecord(
            product_id="prod-dup",
            display_name="Duplicate test",
            description="Duplicate decision fixture.",
            classifications=[decision, decision],
        )

    identifier = ProductIdentifier(identifier_type="sku", value="DUP-001")
    with pytest.raises(ValueError, match="duplicate product identifier id"):
        ProductMasterRecord(
            product_id="prod-dup-identifier",
            display_name="Duplicate identifier test",
            description="Duplicate identifier fixture.",
            identifiers=[identifier, identifier],
        )


@pytest.mark.asyncio
async def test_product_master_repository_persists_history_and_decision_index(tmp_path) -> None:
    """Repository stores full records and searchable decision indexes."""

    repo = ProductMasterRepository(tmp_path / "product_master.db")
    classification = ProductClassificationDecision(
        decision_id="cls-8504409090",
        taric_code="8504409090",
        description="Power supply unit",
        confidence=ConfidenceLevel.HIGH,
        rationale="Classified as a static converter based on function.",
        validity=ProductValidityPeriod(valid_from=date(2026, 1, 1)),
        taric_version="2026-01-01",
    )
    origin = ProductOriginDetermination(
        decision_id="orig-vn",
        country_of_origin="VN",
        target_market="EU",
        trade_agreement="eu_vietnam",
        preference_status="preferential",
        proof_reference="supplier-declaration-2026",
    )
    valuation = ProductValuationNote(
        decision_id="val-fob",
        incoterm="FOB",
        customs_value_basis="Use invoice value plus evidenced freight to EU border.",
        notes="No assists or royalties identified in the product master review.",
    )
    evidence = ProductEvidenceAttachment(
        evidence_id="ev-spec",
        evidence_type="product_specification",
        filename="psu-spec.pdf",
        storage_uri="sqlite://product_master/prod-psu/ev-spec/psu-spec.pdf",
        checksum_sha256="a" * 64,
        linked_decision_ids=[classification.decision_id],
    )
    signoff = ReviewerSignoffReference(
        signoff_id="signoff-review",
        linked_decision_id=classification.decision_id,
        reviewer_actor="reviewer:tariff-team",
        reference_uri="review://SPR-033/signoff-review",
    )
    record = ProductMasterRecord(
        product_id="prod-psu",
        sku="PSU-001",
        display_name="Power supply unit",
        description="AC/DC power supply for industrial control cabinet.",
        classifications=[classification],
        origin_determinations=[origin],
        valuation_notes=[valuation],
        evidence_attachments=[evidence],
        reviewer_signoffs=[signoff],
        metadata={"import_batch": "SPR-033-fixture"},
    )

    stored = await repo.save_product(record, changed_by="importer:test")
    reloaded = await repo.get_product("prod-psu")
    by_sku = await repo.find_by_sku("PSU-001")
    matches = await repo.list_products_by_taric("85044090", reference_date=date(2026, 5, 22))

    assert reloaded is not None
    assert by_sku is not None
    assert stored.change_history[0].change_type == "created"
    assert reloaded.classifications[0].taric_code == "8504409090"
    assert reloaded.origin_determinations[0].trade_agreement == "eu_vietnam"
    assert reloaded.valuation_notes[0].incoterm == "FOB"
    assert reloaded.evidence_attachments[0].checksum_sha256 == "a" * 64
    assert reloaded.reviewer_signoffs[0].reference_uri == "review://SPR-033/signoff-review"
    assert by_sku.product_id == "prod-psu"
    assert [record.product_id for record in matches] == ["prod-psu"]

    with sqlite3.connect(repo.db_path) as conn:
        decision_rows = conn.execute(
            """
            SELECT decision_type, reference_code, country_code, agreement
            FROM product_decision_index
            WHERE product_id = ?
            ORDER BY decision_type
            """,
            ("prod-psu",),
        ).fetchall()

    assert decision_rows == [
        ("classification", "8504409090", None, None),
        ("origin", None, "VN", "eu_vietnam"),
        ("valuation", "transaction_value", None, None),
    ]


@pytest.mark.asyncio
async def test_product_master_repository_helpers_append_changes(tmp_path) -> None:
    """Persistence helpers append decisions, evidence, signoffs, and history."""

    repo = ProductMasterRepository(tmp_path / "product_master.db")
    stored = await repo.save_product(
        ProductMasterRecord(
            product_id="prod-widget",
            sku="WIDGET-001",
            display_name="Widget",
            description="Steel threaded widget.",
        )
    )

    evidence = ProductEvidenceAttachment(
        evidence_id="ev-widget",
        evidence_type="product_specification",
        filename="widget-spec.pdf",
        checksum_sha256="b" * 64,
    )
    classification = ProductClassificationDecision(
        decision_id="cls-widget",
        taric_code="7318156890",
        description="Threaded articles of iron or steel.",
        evidence_ids=[evidence.evidence_id],
    )
    origin = ProductOriginDetermination(
        decision_id="orig-widget",
        country_of_origin="CN",
        preference_status="non_preferential",
        evidence_ids=[evidence.evidence_id],
    )
    valuation = ProductValuationNote(
        decision_id="val-widget",
        basis_type="transaction_value",
        customs_value_basis="Invoice value under Article 70.",
    )
    signoff = ReviewerSignoffReference(
        signoff_id="signoff-widget",
        linked_decision_id=classification.decision_id,
        reviewer_actor="reviewer:classification",
    )

    await repo.attach_evidence(stored.product_id, evidence, changed_by="reviewer:classification")
    await repo.add_classification_decision(
        stored.product_id,
        classification,
        changed_by="reviewer:classification",
    )
    await repo.add_origin_determination(stored.product_id, origin, changed_by="reviewer:origin")
    await repo.add_valuation_note(stored.product_id, valuation, changed_by="reviewer:valuation")
    updated = await repo.record_reviewer_signoff(
        stored.product_id,
        signoff,
        changed_by="reviewer:classification",
    )
    matches = await repo.list_products_by_taric("7318156890")

    assert updated.current_classification() == classification
    assert updated.current_origin() == origin
    assert updated.current_valuation_note() == valuation
    assert updated.reviewer_signoffs[0].signoff_id == "signoff-widget"
    assert [change.change_type for change in updated.change_history] == [
        "created",
        "evidence_attached",
        "classification_added",
        "origin_added",
        "valuation_note_added",
        "signoff_recorded",
    ]
    assert matches[0].product_id == "prod-widget"


@pytest.mark.asyncio
async def test_product_master_repository_raises_for_missing_product(tmp_path) -> None:
    """Helper mutations fail clearly when the product is missing."""

    repo = ProductMasterRepository(tmp_path / "product_master.db")
    decision = ProductClassificationDecision(
        decision_id="cls-missing",
        taric_code="8504403000",
        description="Static converters",
    )

    with pytest.raises(ProductMasterNotFoundError, match="missing-product"):
        await repo.add_classification_decision("missing-product", decision)
