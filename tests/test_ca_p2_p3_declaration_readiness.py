"""Tests for CA-P2-036 through CA-P3-041 declaration readiness work."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path  # noqa: TC003

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import (
    ItemDetailPanel,
    _classification_confirmation_missing_for_data,
    _classification_workbench_data,
)
from customs_assistant.audit_pack import build_batch_audit_pack_export
from customs_assistant.batch.declaration_completeness import build_declaration_completeness_resolution
from customs_assistant.batch.declaration_lines import DeclarationDocumentReference, NormalizedDeclarationLine
from customs_assistant.batch.models import BatchJob, ProcessedLineItem
from customs_assistant.core.config import CustomsConfig
from customs_assistant.core.models import (
    Alternative,
    ConfidenceLevel,
    LicenceOrRestrictionRequirement,
    TaricMeasureRisk,
)
from customs_assistant.core.product_master import (
    ProductClassificationDecision,
    ProductMasterRecord,
    ProductMasterRepository,
    ProductValuationNote,
)
from customs_assistant.core.startup_diagnostics import (
    StartupComponent,
    StartupComponentStatus,
    build_startup_diagnostics,
)
from customs_assistant.declaration.compliance import (
    Box44AdditionalInformation,
    DeclarationDocumentCode,
    DocumentCodeSeries,
    ProcedureCodeSelection,
    ScreeningArea,
    build_compliance_profile_from_taric_risks,
)
from customs_assistant.declaration.models import (
    DeclarationDraft,
    DeclarationLineDraft,
    DeclarationParty,
    DeclarationPartyRole,
    DeclarationReadinessStatus,
    DeclarationValue,
    GoodsLineDraft,
)
from customs_assistant.observability.broker_workflow import (
    BrokerReviewFeedback,
    BrokerSaveTimeAnswer,
    BrokerWorkflowAnalyticsRepository,
    BrokerWorkflowEventName,
    build_broker_workflow_event,
)
from customs_assistant.valuation.incoterm_preprocessor import IncotermPreprocessor
from customs_assistant.valuation.models import ProvisionalValuation, ValuationInput
from tools.content_ingest.gold.build_ecj_local_index import build_ecj_local_index


def _steel_risk() -> TaricMeasureRisk:
    return TaricMeasureRisk(
        code="7208512000",
        measure_type_id=410,
        label="Import licence required",
        risk_category="licence",
        severity="review_required",
        licence_or_restriction=LicenceOrRestrictionRequirement(
            required=True,
            requirement_type="licence",
            document_code="C678",
            blocking=True,
        ),
        regulation_oj_ref="OJ L 2026/1",
    )


def _batch() -> BatchJob:
    return BatchJob(
        job_id="batch-3doc",
        status="complete",
        total_items=1,
        processed_items=1,
        items=[
            ProcessedLineItem(
                line_number=1,
                description="Hot-rolled steel plate",
                taric_code="7208512000",
                classification_confidence=ConfidenceLevel.MEDIUM,
                confidence_reasoning="Steel grade evidence needs reviewer confirmation.",
                alternatives=[
                    Alternative(
                        code="7208529900",
                        description="Other steel plate",
                        reason_rejected="Thickness evidence supports the selected code.",
                    )
                ],
                origin_country="CN",
                preference_eligible=False,
                origin_rule="Non-preferential origin from mill certificate.",
                origin_evidence=["mill certificate page 2 line 14"],
                origin_citations=["UCC origin guidance | Article 60"],
                invoice_value=10000.0,
                currency="EUR",
                customs_value=10500.0,
                duty_rate=7.5,
                duty_amount=787.5,
                valuation_method_used="transaction_value",
                duty_breakdown="Invoice value plus freight to EU border.",
                measure_risks=[_steel_risk()],
                regulatory_warnings=["CBAM candidate steel goods require review."],
                regulatory_citations=["TARIC measure | OJ L 2026/1"],
                declaration_evidence_ids=["invoice.pdf:p1:l10", "packing-list.pdf:p1:l4"],
                declaration_source_types=["invoice", "packing_list", "bill_of_lading"],
                declaration_lineage_json=[
                    json.dumps(
                        {
                            "source": "invoice.pdf",
                            "page": 1,
                            "line": 10,
                            "table": "goods",
                        }
                    )
                ],
            )
        ],
    )


def test_audit_pack_export_includes_lineage_and_not_ready_declaration_draft() -> None:
    """A three-document batch exports a defensible audit pack and draft blockers."""

    profile = build_compliance_profile_from_taric_risks(
        line_id="decl-line-001",
        taric_code="7208512000",
        risks=[_steel_risk()],
    )

    export = build_batch_audit_pack_export(
        batch=_batch(),
        compliance_profiles=[profile],
        generated_at=datetime(2026, 5, 26),
    )

    assert export.pdf_bytes.startswith(b"%PDF")
    assert export.filing_readiness is DeclarationReadinessStatus.NOT_READY_FOR_FILING
    assert export.declaration_draft is not None
    assert "7208.51.20.00" in export.markdown
    assert "7208.52.99.00" in export.markdown
    assert "7208512000" in export.json_text
    assert "7208529900" in export.json_text
    assert "mill certificate page 2 line 14" in export.markdown
    assert "invoice.pdf:p1:l10" in export.markdown
    assert "CBAM candidate" in export.markdown
    assert "not_ready_for_filing" in export.json_text
    assert "document_codes" in export.json_text
    finding_paths = {
        finding.field_path
        for finding in export.declaration_draft.readiness_findings
    }
    assert "lines.decl-line-001.screenings.cbam" in finding_paths
    assert "lines.decl-line-001.vat_excise" in finding_paths


def test_audit_pack_export_handles_missing_origin_without_crashing() -> None:
    """Audit export keeps missing origin as a blocker instead of crashing."""

    batch = _batch()
    batch.items[0].origin_country = None

    export = build_batch_audit_pack_export(batch=batch)

    assert export.pdf_bytes.startswith(b"%PDF")
    assert export.declaration_draft is not None
    assert any(
        finding.field_path == "lines.decl-line-001.goods.origin_country"
        for finding in export.declaration_draft.readiness_findings
    )


def test_declaration_draft_schema_blocks_until_mandatory_fields_are_confirmed() -> None:
    """Stable declaration draft schema identifies missing filing fields."""

    incomplete = DeclarationDraft(declaration_id="decl-missing")

    assert incomplete.readiness_status is DeclarationReadinessStatus.NOT_READY_FOR_FILING
    assert {finding.field_path for finding in incomplete.readiness_findings} >= {
        "parties.importer",
        "parties.exporter",
        "parties.declarant",
        "lines",
    }

    complete = DeclarationDraft(
        declaration_id="decl-ready",
        parties=(
            DeclarationParty(role=DeclarationPartyRole.IMPORTER, name="Importer", eori="BG123", confirmed=True),
            DeclarationParty(role=DeclarationPartyRole.EXPORTER, name="Exporter", confirmed=True),
            DeclarationParty(role=DeclarationPartyRole.DECLARANT, name="Declarant", eori="BG999", confirmed=True),
        ),
        lines=(
            DeclarationLineDraft(
                goods=GoodsLineDraft(
                    line_id="decl-line-001",
                    description="Steel plate",
                    commodity_code="7208512000",
                    quantity=Decimal("10"),
                    unit="kg",
                    origin_country="CN",
                    value=DeclarationValue(amount=Decimal("1000"), currency="EUR"),
                ),
                procedure=ProcedureCodeSelection(
                    requested_procedure="40",
                    previous_procedure="00",
                    additional_procedure_codes=("F15",),
                    confirmed=True,
                ),
                document_codes=(
                    DeclarationDocumentCode(
                        code="Y999",
                        series=DocumentCodeSeries.Y,
                        label="CBAM evidence",
                        confirmed=True,
                    ),
                ),
                box44_additional_information=(
                    Box44AdditionalInformation(code="CBAM-REVIEW", confirmed=True),
                ),
            ),
        ),
    )

    assert complete.schema_version.endswith(".v1")
    assert complete.readiness_status is DeclarationReadinessStatus.FILING_READY
    assert complete.readiness_findings == ()


def test_compliance_profile_maps_measures_to_document_codes_and_completeness_blockers() -> None:
    """Measure-derived document codes and screenings block filing readiness."""

    profile = build_compliance_profile_from_taric_risks(
        line_id="decl-line-001",
        taric_code="7208512000",
        risks=[_steel_risk()],
    )

    assert {screening.area for screening in profile.screenings} >= {
        ScreeningArea.DUAL_USE,
        ScreeningArea.EU_SANCTIONS,
        ScreeningArea.CBAM,
        ScreeningArea.PROHIBITIONS_RESTRICTIONS,
    }
    assert {"Y999", "Y901", "C999", "C678"} <= {code.code for code in profile.document_codes}
    assert profile.blocking_reasons()

    line = NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="src-1",
        description="Hot-rolled steel plate",
        quantity=10,
        value="1000",
        currency="EUR",
        origin_country="CN",
        document_references=[
            DeclarationDocumentReference(
                source_document="invoice.pdf",
                field_path="goods[0]",
                excerpt="Hot-rolled steel plate",
            )
        ],
    )
    resolution = build_declaration_completeness_resolution(
        shipment_id="decl-001",
        lines=[line],
        compliance_profiles=[profile],
    )

    blocker_keys = {blocker.field_key for blocker in resolution.blockers}
    assert "procedure.code" in blocker_keys
    assert "document_code.Y999" in blocker_keys
    assert "box44.CBAM-REVIEW" in blocker_keys
    assert "vat_excise.review" in blocker_keys


def test_incoterms_version_review_for_cip_dpu_and_dat() -> None:
    """Incoterms version capture flags 2010/2020 CIP, DPU, and DAT differences."""

    preprocessor = IncotermPreprocessor()
    cip_missing = preprocessor.enrich(
        ValuationInput(base_price=Decimal("100"), currency="EUR", invoice_date=date(2026, 5, 26), incoterm="CIP")
    )
    dpu_2010 = preprocessor.enrich(
        ValuationInput(
            base_price=Decimal("100"),
            currency="EUR",
            invoice_date=date(2026, 5, 26),
            incoterm="DPU",
            incoterms_version="2010",
        )
    )
    dat_2020 = preprocessor.enrich(
        ValuationInput(
            base_price=Decimal("100"),
            currency="EUR",
            invoice_date=date(2026, 5, 26),
            incoterm="DAT",
            incoterms_version="2020",
        )
    )

    assert cip_missing.incoterms_version_review_required is True
    assert any("2010 vs 2020" in warning for warning in cip_missing.warnings)
    assert any("DPU is an Incoterms 2020 term" in warning for warning in dpu_2010.warnings)
    assert any("DAT was replaced by DPU" in warning for warning in dat_2020.warnings)


def test_provisional_valuation_model_and_audit_pack_status() -> None:
    """Audit packs distinguish provisional from final customs value."""

    batch = _batch()
    batch.items[0].provisional_valuation = ProvisionalValuation(
        reason="Royalty true-up expected after import.",
        expected_adjustment_type="royalty",
        estimated_value_min=Decimal("10000"),
        estimated_value_max=Decimal("12000"),
        follow_up_date=date(2026, 8, 1),
        guarantee_required=True,
        reviewer_confirmed=True,
    )

    export = build_batch_audit_pack_export(batch=batch)

    assert export.line_summaries[0].provisional_valuation is not None
    assert "Provisional valuation" in export.markdown
    assert "Royalty true-up" in export.markdown


def test_audit_pack_surfaces_duty_amount_override() -> None:
    """Audit packs distinguish reviewer duty overrides from calculated duty."""

    batch = _batch()
    batch.items[0].duty_amount = 800.0
    batch.items[0].duty_amount_override = 800.0

    export = build_batch_audit_pack_export(batch=batch)

    assert "Duty amount override: 800.0 EUR" in export.markdown
    assert "Duty amount override applied" in export.line_summaries[0].manual_confirmations
    assert "Duty amount override: 800.0 EUR" in export.json_text


def test_candidate_workbench_blocks_approval_until_candidate_confirmed() -> None:
    """UI disables final approval for unconfirmed classification candidates."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Laptop computer",
        taric_code="8471300000",
        classification_confidence=ConfidenceLevel.MEDIUM,
        alternatives=[
            Alternative(
                code="8517620000",
                description="Network apparatus",
                reason_rejected="Possible alternative until reviewer confirmation.",
            )
        ],
    )

    blocked_html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()
    item.classification_candidate_confirmed = True
    ready_html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()

    assert "classification candidate confirmation" in blocked_html
    assert "disabled" in blocked_html
    assert "classification candidate confirmation" not in ready_html


def test_candidate_workbench_supports_reviewer_candidate_and_strict_confirmation() -> None:
    """Workbench shows primary, alternatives, reviewer candidate and gates all TARIC choices."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Router",
        taric_code="8517620000",
        classification_confidence=ConfidenceLevel.HIGH,
        alternatives=[
            Alternative(
                code="8471500000",
                description="Processing unit",
                reason_rejected="Network function is more specific.",
            )
        ],
        reviewer_candidate_code="8517699000",
        reviewer_candidate_description="Other communication apparatus",
        reviewer_candidate_reasoning="Reviewer wants to compare against residual heading.",
    )

    data = _classification_workbench_data(item.model_dump())
    candidate_codes = [candidate.get("taric_code") for candidate in data["candidates"]]
    html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()

    assert _classification_confirmation_missing_for_data(item.model_dump()) is True
    assert candidate_codes == ["8517620000", "8471500000", "8517699000"]
    assert "reviewer candidate" in html
    assert "8517699000" in html


def test_candidate_workbench_shows_reviewer_candidate_placeholder_for_alternatives() -> None:
    """Empty reviewer candidate controls stay hidden until the reviewer supplies one."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Router",
        taric_code="8517620000",
        classification_confidence=ConfidenceLevel.HIGH,
        alternatives=[
            Alternative(
                code="8471500000",
                description="Processing unit",
                reason_rejected="Network function is more specific.",
            )
        ],
    )

    html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()

    assert "reviewer candidate pending" not in html
    assert "enter alternative code" not in html


@pytest.mark.asyncio
async def test_startup_diagnostics_warn_for_missing_optional_indexes(tmp_path: Path) -> None:
    """Startup diagnostics report optional readiness without crashing."""

    content_dir = tmp_path / "regulatory_content"
    content_dir.mkdir()
    (content_dir / "manifest.json").write_text(
        json.dumps(
            {
                "corpus_version": "fixture-v1",
                "build_timestamp": "2026-05-26T00:00:00Z",
                "source_checksums": {},
                "origin_vector_index_path": "missing-chroma",
                "taric_measure_count": 12,
            }
        ),
        encoding="utf-8",
    )
    config = CustomsConfig(data_path=str(tmp_path))

    report = await build_startup_diagnostics(config=config)

    statuses = {item.component: item.status for item in report.items}
    # A manifest without the runtime SQLite bundle is not healthy TARIC content.
    assert statuses[StartupComponent.REGULATORY_CONTENT] is StartupComponentStatus.MISSING
    assert statuses[StartupComponent.PRODUCT_MASTER] is StartupComponentStatus.MISSING
    assert statuses[StartupComponent.ORIGIN_VECTOR_INDEX] is StartupComponentStatus.MISSING

    required_report = await build_startup_diagnostics(
        config=config,
        required_components={StartupComponent.PRODUCT_MASTER},
    )
    assert required_report.overall_status == "failing"


@pytest.mark.asyncio
async def test_product_master_reuse_candidates_surface_confirmed_decisions(tmp_path: Path) -> None:
    """Product master returns repeat SKU/description decisions for reviewer reuse."""

    repo = ProductMasterRepository(tmp_path / "product_master.db")
    await repo.save_product(
        ProductMasterRecord(
            product_id="prod-steel",
            sku="STEEL-PLATE-01",
            display_name="Steel plate",
            description="Hot rolled steel plate",
            metadata={"importer_id": "importer-bg"},
            classifications=[
                ProductClassificationDecision(
                    decision_id="cls-steel",
                    taric_code="7208512000",
                    description="Hot rolled steel plate",
                    confidence=ConfidenceLevel.HIGH,
                )
            ],
            valuation_notes=[
                ProductValuationNote(
                    decision_id="val-steel",
                    incoterm="CIF",
                    customs_value_basis="Reuse invoice plus freight method.",
                )
            ],
        )
    )

    matches = await repo.find_reuse_candidates(
        description="Hot rolled steel plate",
        sku="STEEL-PLATE-01",
        importer_id="importer-bg",
    )
    wrong_importer = await repo.find_reuse_candidates(
        description="Hot rolled steel plate",
        sku="STEEL-PLATE-01",
        importer_id="other-importer",
    )
    omitted_importer = await repo.find_reuse_candidates(
        description="Hot rolled steel plate",
        sku="STEEL-PLATE-01",
    )

    assert matches[0].classification is not None
    assert matches[0].classification.taric_code == "7208512000"
    assert matches[0].valuation_note is not None
    assert matches[0].importer_match is True
    assert wrong_importer == []
    assert omitted_importer == []


@pytest.mark.asyncio
async def test_broker_workflow_analytics_redacts_feedback_and_persists(tmp_path: Path) -> None:
    """Feedback events persist without leaking PII or invoice values."""

    feedback = BrokerReviewFeedback(
        correction_topics=("classification", "box 44"),
        correction_note="Corrected Acme Imports Ltd invoice value EUR 10,000 by broker@example.com.",
        would_save_time=BrokerSaveTimeAnswer.YES,
    )
    repo = BrokerWorkflowAnalyticsRepository(tmp_path / "broker_analytics.db")

    event = await repo.record_feedback(job_id="job-1", session_id="session-1", feedback=feedback)
    stored = await repo.list_events()
    correction_event = build_broker_workflow_event(
        event_name=BrokerWorkflowEventName.MANUAL_CORRECTION,
        job_id="job-1",
        manual_correction_fields=("procedure_code", "box_44"),
        metadata={"supplier_name": "Sensitive Supplier Ltd", "field_count": 2},
    )

    assert "Acme" not in (event.feedback_note_redacted or "")
    assert "10,000" not in (event.feedback_note_redacted or "")
    assert "broker@example.com" not in (event.feedback_note_redacted or "")
    assert stored == [event]
    assert correction_event.metadata["supplier_name"] == "[REDACTED]"
    assert correction_event.manual_correction_fields == ("procedure_code", "box_44")


@pytest.mark.asyncio
async def test_ecj_local_index_build_script_stats_smoke(tmp_path: Path) -> None:
    """ECJ index build wrapper can inspect missing artifacts without network calls."""

    stats = await build_ecj_local_index(data_dir=tmp_path, stats_only=True)

    assert stats["status"] == "no_index"
