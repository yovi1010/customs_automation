"""Tests for SPR-034 regulatory change impact monitoring."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from customs_assistant.core.content.models import ContentManifest
from customs_assistant.core.models import ConfidenceLevel
from customs_assistant.core.product_master import (
    ProductClassificationDecision,
    ProductEvidenceAttachment,
    ProductMasterRecord,
    ProductMasterRepository,
    ProductOriginDetermination,
    ProductValidityPeriod,
)
from customs_assistant.core.regulatory_change_impact import (
    RegulatoryChangeFamily,
    RegulatoryChangeHint,
    RegulatoryDecisionDomain,
    RegulatoryImpactSeverity,
    build_regulatory_change_impact_report,
    compare_content_snapshots,
)


def _manifest(version: str, checksums: dict[str, str]) -> ContentManifest:
    return ContentManifest(
        corpus_version=version,
        build_timestamp=datetime(2026, 5, 22, tzinfo=UTC),
        source_checksums=checksums,
        row_counts={"taric_measures": 10},
    )


def _product(
    *,
    product_id: str = "prod-psu",
    sku: str = "PSU-001",
    taric_code: str = "8504409090",
    agreement: str = "eu_vietnam",
) -> ProductMasterRecord:
    classification = ProductClassificationDecision(
        decision_id=f"cls-{product_id}",
        taric_code=taric_code,
        description="Static converter for industrial equipment.",
        confidence=ConfidenceLevel.HIGH,
        validity=ProductValidityPeriod(valid_from=date(2026, 1, 1)),
        evidence_ids=["ev-bti"],
        taric_version="content-v1",
    )
    origin = ProductOriginDetermination(
        decision_id=f"orig-{product_id}",
        country_of_origin="VN",
        target_market="EU",
        trade_agreement=agreement,
        preference_status="preferential",
        evidence_ids=["ev-origin"],
        validity=ProductValidityPeriod(valid_from=date(2026, 1, 1)),
    )
    return ProductMasterRecord(
        product_id=product_id,
        sku=sku,
        display_name=f"Product {sku}",
        description="Industrial power supply.",
        classifications=[classification],
        origin_determinations=[origin],
        evidence_attachments=[
            ProductEvidenceAttachment(
                evidence_id="ev-bti",
                evidence_type="bti",
                linked_decision_ids=[classification.decision_id],
            )
        ],
    )


def test_compare_content_snapshots_emits_family_and_hint_scope() -> None:
    """Manifest checksum deltas become typed source changes."""

    previous = _manifest(
        "content-v1",
        {"taric_measures/official_measures.json": "a" * 64},
    )
    current = _manifest(
        "content-v2",
        {"taric_measures/official_measures.json": "b" * 64},
    )

    changes = compare_content_snapshots(
        previous,
        current,
        change_hints=[
            RegulatoryChangeHint(
                source_key="taric_measures/official_measures.json",
                affected_taric_codes=("850440",),
                reason="Duty expression changed for static converters.",
                severity=RegulatoryImpactSeverity.BLOCKING,
            )
        ],
    )

    assert len(changes) == 1
    assert changes[0].family is RegulatoryChangeFamily.TARIC_MEASURE
    assert changes[0].affected_taric_codes == ("850440",)
    assert changes[0].severity is RegulatoryImpactSeverity.BLOCKING
    assert changes[0].reason == "Duty expression changed for static converters."


def test_regulatory_change_report_flags_matching_taric_decisions() -> None:
    """TARIC/CN changes flag only stored products whose current code matches."""

    previous = _manifest(
        "content-v1",
        {"taric_measures/official_measures.json": "a" * 64},
    )
    current = _manifest(
        "content-v2",
        {"taric_measures/official_measures.json": "b" * 64},
    )
    matching = _product()
    unrelated = _product(
        product_id="prod-widget",
        sku="WIDGET-001",
        taric_code="7318156890",
    )

    report = build_regulatory_change_impact_report(
        products=[matching, unrelated],
        previous=previous,
        current=current,
        change_hints=[
            RegulatoryChangeHint(
                source_key="taric_measures/official_measures.json",
                affected_taric_codes=("850440",),
                reason="Review ADD/CVD and duty-rate exposure for static converters.",
            )
        ],
        reference_date=date(2026, 5, 22),
    )

    assert report.evaluated_product_count == 2
    assert report.impacted_product_ids == ("prod-psu",)
    assert report.product_count_requiring_review == 1
    assert report.impacts[0].decision_domain is RegulatoryDecisionDomain.CLASSIFICATION
    assert report.impacts[0].taric_code == "8504409090"
    assert "taric.measures" in report.impacts[0].review_fields


def test_regulatory_change_report_flags_origin_agreement_decisions() -> None:
    """Origin treaty source changes flag products that rely on the agreement."""

    previous = _manifest(
        "content-v1",
        {"origin_treaties/eu_vietnam.json": "c" * 64},
    )
    current = _manifest(
        "content-v2",
        {"origin_treaties/eu_vietnam.json": "d" * 64},
    )

    report = build_regulatory_change_impact_report(
        products=[
            _product(product_id="prod-evfta", sku="EVFTA-001", agreement="eu_vietnam"),
            _product(product_id="prod-ceta", sku="CETA-001", agreement="ceta"),
        ],
        previous=previous,
        current=current,
        change_hints=[
            RegulatoryChangeHint(
                family=RegulatoryChangeFamily.ORIGIN_TREATY,
                affected_agreements=("eu_vietnam",),
                reason="EVFTA PSR annex was refreshed.",
            )
        ],
        reference_date=date(2026, 5, 22),
    )

    assert report.impacted_product_ids == ("prod-evfta",)
    impact = report.impacts[0]
    assert impact.decision_domain is RegulatoryDecisionDomain.ORIGIN
    assert impact.trade_agreement == "eu_vietnam"
    assert "origin.product_specific_rule" in impact.review_fields
    assert "1 regulatory content change" in report.summary


def test_bti_and_ecj_changes_can_match_linked_evidence_without_code_hints() -> None:
    """Precedent refreshes can flag decisions linked to BTI or ECJ evidence."""

    previous = _manifest("content-v1", {"bti/daily.csv": "e" * 64})
    current = _manifest("content-v2", {"bti/daily.csv": "f" * 64})

    report = build_regulatory_change_impact_report(
        products=[_product()],
        previous=previous,
        current=current,
        reference_date=date(2026, 5, 22),
    )

    assert report.impacted_product_ids == ("prod-psu",)
    assert report.impacts[0].family is RegulatoryChangeFamily.BTI
    assert "classification.bti_precedent" in report.impacts[0].review_fields


@pytest.mark.asyncio
async def test_product_master_repository_lists_products_for_monitor(tmp_path) -> None:
    """Repository can feed stored products into the impact monitor."""

    repo = ProductMasterRepository(tmp_path / "product_master.db")
    await repo.save_product(_product(product_id="prod-b", sku="B-001"))
    await repo.save_product(_product(product_id="prod-a", sku="A-001"))
    await repo.save_product(
        _product(product_id="prod-archived", sku="Z-001").model_copy(update={"status": "archived"})
    )

    active_products = await repo.list_products(status="active")
    all_products = await repo.list_products()

    assert [product.sku for product in active_products] == ["A-001", "B-001"]
    assert [product.product_id for product in all_products] == [
        "prod-a",
        "prod-b",
        "prod-archived",
    ]
