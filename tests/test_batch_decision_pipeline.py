"""Batch decision pipeline line-group exposure tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from customs_assistant.batch import decision_pipeline as pipeline_module
from customs_assistant.batch.approved_snapshot_handoff import ApprovedSnapshotHandoffBlockedError
from customs_assistant.batch.decision_pipeline import (
    BatchDecisionPipeline,
    BatchDecisionPipelineResult,
    _clear_duty_when_taric_enrichment_skipped,
    _lines_with_selected_classification,
    _processed_item_from_declaration,
    _provider_report,
    _source_identity_sha256,
    _stage_identity,
    _valuation_lines_with_approved_taric_only,
)
from customs_assistant.batch.decision_trace import _selected_taric_code
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationWorkbench,
    DocumentCodeCandidateExpansion,
    _candidates_for_result,
    classify_declaration_line,
)
from customs_assistant.batch.declaration_export import _commodity_code
from customs_assistant.batch.declaration_line_grouping import (
    DeclarationLineGroupingCodeSource,
    group_declaration_lines_for_classification,
    group_declaration_lines_for_review,
)
from customs_assistant.batch.declaration_lines import (
    ClassificationEvidenceProfile,
    DeclarationLineNormalizationResult,
    DocumentSuppliedClassificationCode,
    NormalizedDeclarationLine,
    ProductMasterMatch,
    classification_eligible_line_hs_code,
)
from customs_assistant.batch.declaration_valuation import declaration_valuation_input_from_lines
from customs_assistant.batch.document_intelligence import DocumentBundle
from customs_assistant.batch.document_intelligence.models import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationSourceAnchor,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    ExtractionRunStatus,
    ExtractionRunTrace,
    GoodsDeclarationFacts,
    InvoiceDeclarationFacts,
)
from customs_assistant.batch.document_intelligence.snapshots import (
    PacketSnapshotLedger,
    ReviewedPacketSnapshot,
)
from customs_assistant.batch.document_intelligence.validation import (
    DocumentValidationReport,
    DocumentValidationStatus,
)
from customs_assistant.batch.duty_treatment import EU_TR_CUSTOMS_UNION_ATR, UNRESOLVED_DUTY_RATE
from customs_assistant.batch.models import (
    BatchJob,
    JobStatus,
    OriginEvidenceAttachment,
    ProcessedLineItem,
    UploadedInvoice,
)
from customs_assistant.batch.origin_results import DutyTreatmentResult
from customs_assistant.batch.processor import BatchProcessor
from customs_assistant.batch.taric_enrichment import (
    DeclarationTaricEnrichment,
    TaricReviewComponentStatus,
    TaricReviewComponentStatuses,
)
from customs_assistant.core.models import ConfidenceLevel, ValuationResult
from customs_assistant.core.regulatory_context import TaricRegulatoryContext
from customs_assistant.valuation.declaration_worksheet import DeclarationValuationShipmentInput

from .batch_set1_helpers import (
    FakeClassifier,
    hostalen_classification_result,
    hostalen_document_bundle,
)


def test_valuation_receives_taric_only_after_explicit_classification_approval() -> None:
    """Valuation may run early, but its provider cannot query duty from a draft code."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-duty-gate",
        source_line_id="source-line-duty-gate",
        description="Synthetic resin",
        hs_code="3904100080",
        value="1000.00 EUR",
        currency="EUR",
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
    )

    pending = _valuation_lines_with_approved_taric_only([line], [workbench])
    assert pending[0].hs_code is None
    assert pending[0].line_id == line.line_id
    assert pending[0].value == line.value

    workbench.decision.status = DeclarationClassificationDecisionStatus.APPROVED
    approved = _valuation_lines_with_approved_taric_only([line], [workbench])
    assert approved[0].hs_code == "3904100080"


class FakeExpansionProvider:
    """Document-code expansion fake used instead of live TARIC."""

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand the SET_1 document CN to a deterministic TARIC candidate."""

        _ = language
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Polyethylene having a specific gravity of 0.94 or more, other",
                source_document="Bill_of_Lading.pdf",
                confidence=0.9,
            )
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("provisional", [False, True])
@pytest.mark.parametrize("package_problem", [False, True])
async def test_pipeline_promotes_document_hs_code_and_selects_declarable_taric(provisional: bool, package_problem: bool) -> None:
    invoice = "commercial_invoice.pdf"
    certificate = "certificat_origin.pdf"
    invoice_total = _declaration_fact("invoice.goods_value", "25712.50 EUR", invoice)
    bundle = DocumentBundle(
        bundle_id="document-code-promotion",
        documents=[
            DocumentRecord(
                document_id=invoice,
                filename=invoice,
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.95,
                page_range=[1],
            ),
            DocumentRecord(
                document_id=certificate,
                filename=certificate,
                document_type=DocumentType.CERTIFICATE_OF_ORIGIN,
                role=DocumentRole.SUPPORTING_ORIGIN,
                confidence=0.95,
                page_range=[1],
            ),
        ],
        declaration_facts=DeclarationFactBundle(
            invoice=InvoiceDeclarationFacts(
                invoice_date=_declaration_fact("invoice.date", "09.02.2024", invoice),
                goods_value=invoice_total,
                total_amount=invoice_total.model_copy(deep=True),
            ),
            goods=GoodsDeclarationFacts(
                lines=[
                    DeclarationGoodsLine(
                        line_id="goods-001",
                        description=_declaration_fact(
                            "goods.description",
                            "PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                            invoice,
                        ),
                        quantity=_declaration_fact("goods.quantity", "23.375", invoice),
                        unit=_declaration_fact("goods.unit", "MT", invoice),
                        value=_declaration_fact("goods.value", "25712.50 EUR", invoice),
                        currency=_declaration_fact("goods.currency", "EUR", invoice),
                        source_document_type=DocumentType.COMMERCIAL_INVOICE,
                    )
                ]
            ),
            alternatives=[
                _declaration_fact(
                    "goods.document_hs_code",
                    "39012090",
                    certificate,
                    excerpt="HS-No 39012090",
                )
            ],
        ),
    )
    pipeline = BatchDecisionPipeline()
    if package_problem:
        from tests.test_packet_discrepancy_regressions import packet_rows
        bundle.declaration_facts.packages = packet_rows().declaration_facts.packages
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])
    classifier = FakeClassifier(hostalen_classification_result())

    job = BatchJob(job_id=bundle.bundle_id, document_bundle=bundle)
    if provisional:
        from app.routes.batch_flow_resolution import ensure_job_packet_review_state
        ensure_job_packet_review_state(job)
    result = await pipeline.run(
        job=job,
        provisional=provisional,
        document_bundle=bundle,
        classifier=classifier,
        document_code_expansion_provider=FakeExpansionProvider(),
        valuation_provider=FakeValuationProvider(),
    )

    assert classifier.items[0].taric_code == "39012090"
    assert result.normalized_lines[0].hs_code == "3901209000"
    assert result.processed_items[0].taric_code == "3901209000"
    assert result.processed_items[0].customs_value == 25712.5
    assert result.line_set_integrity.status == "ready"
    pipeline._determine_origin_preferences.assert_awaited_once()

    if provisional:
        assert job.packet_snapshot_ledger.active_approval is None
        assert job.approved_extraction_handoff is None


def _declaration_fact(
    key: str,
    value: str,
    document: str,
    *,
    excerpt: str | None = None,
) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=(
            DeclarationFactCategory.INVOICE
            if key.startswith("invoice.")
            else DeclarationFactCategory.GOODS
        ),
        value=value,
        confidence=0.94,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document=document,
                source_document_id=document,
                field_path=key,
                excerpt=excerpt or value,
                page_number=1,
                confidence=0.94,
            )
        ],
    )


@pytest.mark.asyncio
async def test_pipeline_never_calls_domain_provider_for_unapproved_snapshot() -> None:
    bundle = hostalen_document_bundle()
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="snapshot-unapproved",
        packet_id=bundle.bundle_id,
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={},
        command_log_position=0,
        reviewed_values={},
        schema_versions={"schema_extraction_result": "schema_extraction_result.v1"},
        actor_id="reviewer",
        created_at=datetime(2026, 7, 17, tzinfo=UTC),
    )
    job = BatchJob(
        job_id=bundle.bundle_id,
        owner_id="owner-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id=bundle.bundle_id,
            owner_id="owner-1",
        ).add_snapshot(snapshot),
    )
    classifier = AsyncMock()

    with pytest.raises(ApprovedSnapshotHandoffBlockedError) as raised:
        await BatchDecisionPipeline().run(
            job=job,
            document_bundle=bundle,
            classifier=classifier,
        )

    assert raised.value.handoff.issues[0].issue_id == "approved_handoff.snapshot_not_approved"
    classifier.assert_not_awaited()


@pytest.mark.asyncio
async def test_pipeline_normalizes_the_reviewed_packet_scalar_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Domain input starts from reviewed scalars while the source bundle stays raw."""

    bundle = hostalen_document_bundle()
    source_origin = bundle.declaration_facts.countries.origin_country
    source_incoterm = bundle.declaration_facts.incoterms.incoterm
    assert source_origin is not None
    assert source_incoterm is not None
    captured: dict[str, str] = {}

    def capture_normalization(facts: object, **_kwargs: object) -> DeclarationLineNormalizationResult:
        countries = getattr(facts, "countries")
        incoterms = getattr(facts, "incoterms")
        captured["origin"] = str(getattr(getattr(countries, "origin_country"), "value"))
        captured["incoterm"] = str(getattr(getattr(incoterms, "incoterm"), "value"))
        return DeclarationLineNormalizationResult()

    monkeypatch.setattr(pipeline_module, "normalize_declaration_lines", capture_normalization)
    snapshot = ReviewedPacketSnapshot.build(
        snapshot_id="scalar-projection",
        packet_id=bundle.bundle_id,
        owner_id="owner-1",
        revision=0,
        base_artifact_hashes={"ocr": "a" * 64},
        command_log_position=0,
        reviewed_values={
            "country.origin_country": "JP",
            "incoterm.code": "FOB",
        },
        actor_id="reviewer",
        created_at=datetime(2026, 9, 9, tzinfo=UTC),
    )
    job = BatchJob(
        job_id=bundle.bundle_id,
        owner_id="owner-1",
        packet_snapshot_ledger=PacketSnapshotLedger.empty(
            packet_id=bundle.bundle_id,
            owner_id="owner-1",
        ).add_snapshot(snapshot),
    )

    await BatchDecisionPipeline().run(job=job, document_bundle=bundle)

    assert captured == {"origin": "JP", "incoterm": "FOB"}
    assert source_origin.value != "JP"
    assert source_incoterm.value != "FOB"


def test_stage_identity_uses_wrapper_configured_provider_and_model() -> None:
    """Classifier/orchestrator wrappers report their actual configured LLM identity."""

    class ConfiguredWrapper:
        _model_provider = "nvidia"
        _model_id = "google/gemma-4-31b-it"

    identity = _stage_identity("classification", ConfiguredWrapper(), "TARICClassifier")

    assert identity.provider == "nvidia"
    assert identity.model == "google/gemma-4-31b-it"


def test_provider_report_marks_each_skipped_decision_stage_independently() -> None:
    """A classified packet does not imply valuation, origin, or TARIC ran."""

    report = {
        identity.stage: identity
        for identity in _provider_report(
            DocumentBundle(bundle_id="partial-stage-report"),
            classifier=FakeClassifier(hostalen_classification_result()),
            valuation_provider=None,
            origin_provider=None,
            taric_provider=None,
            classification_checked=True,
            valuation_checked=False,
            origin_checked=False,
            taric_checked=False,
        )
    }

    assert report["classification"].provider == "FakeClassifier"
    for stage in ("valuation", "origin", "taric"):
        assert report[stage].provider == "not_checked"
        assert report[stage].model == "not_checked"


def test_provisional_taric_keeps_candidate_duty_rate_until_classification_approval() -> None:
    """Pending classification can show a looked-up rate without making it filing-final."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="set8-line-1",
        description="Phosphoric acid",
        customs_value=70021.32,
        duty_rate=5.5,
        duty_amount=3851.17,
    )
    enrichment = DeclarationTaricEnrichment(
        line_id="set8-line-1",
        taric_code="2809200010",
        origin_country="CN",
        regulatory_context=TaricRegulatoryContext(
            effective_date=date(2020, 10, 2),
            origin_country="CN",
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
        ),
        mfn_duty_rate=5.5,
        status="provisional_not_approved",
    )

    BatchDecisionPipeline()._apply_taric_enrichments_to_items([item], [enrichment])

    assert item.duty_rate is None
    assert item.candidate_duty_rate == 5.5
    assert item.duty_amount is None
    assert item.duty_treatment_basis == UNRESOLVED_DUTY_RATE
    assert item.duty_treatment_review_required is True
    assert "classification.approval" in item.missing_information
    assert enrichment.component_statuses.calculation.status == "not_checked"


def test_provisional_atr_customs_union_keeps_zero_candidate_before_approval() -> None:
    """A.TR + TR dispatch can show official CU 0% as a reviewable candidate."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="decl-line-001",
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=25712.5,
        origin_evidence_attachments=[
            OriginEvidenceAttachment(
                attachment_id="atr-attachment",
                filename="A_TR.pdf",
                sha256="0" * 64,
                mime_type="application/pdf",
                size_bytes=100,
                extraction_status="extracted",
                proof_type="A.TR",
                summary_lines=[
                    "A.TR movement/free-circulation evidence; not product-origin proof."
                ],
            )
        ],
    )
    enrichment = DeclarationTaricEnrichment(
        line_id="decl-line-001",
        taric_code="3901209000",
        origin_country="DE",
        duty_treatment_country="TR",
        regulatory_context=TaricRegulatoryContext(
            effective_date=date(2026, 7, 28),
            origin_country="DE",
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
        ),
        mfn_duty_rate=0.0,
        effective_duty_rate=0.0,
        selected_measure_type_id=106,
        selected_measure_description="Customs Union Duty",
        selected_measure_regulation_id="D0142/96",
        measure_source="fixture-taric-cu",
        status="provisional_not_approved",
        applicability_status="resolved",
    )
    job = BatchJob(
        job_id="hostalen-provisional-duty",
        invoice_date=date(2026, 7, 28),
        regulatory_context=TaricRegulatoryContext(
            effective_date=date(2026, 7, 28),
            origin_country="DE",
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
        ),
    )
    bundle = DocumentBundle(
        declaration_facts=DeclarationFactBundle(
            countries=CountryDeclarationFacts(
                dispatch_country=DeclarationFact(
                    key="country.dispatch_country",
                    category=DeclarationFactCategory.COUNTRY,
                    value="Turkiye",
                )
            )
        )
    )

    BatchDecisionPipeline()._apply_taric_enrichments_to_items(
        [item],
        [enrichment],
        job=job,
        bundle=bundle,
    )

    assert item.duty_rate is None
    assert item.candidate_duty_rate == 0.0
    assert item.duty_amount is None
    assert item.duty_treatment_basis == UNRESOLVED_DUTY_RATE
    assert item.duty_treatment_review_required is True
    assert "classification.approval" in item.missing_information
    assert enrichment.component_statuses.calculation.status == "not_checked"


@pytest.mark.asyncio
async def test_pipeline_taric_enrichment_includes_provisional_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pending selected codes are included in the pipeline TARIC lookup."""

    captured: dict[str, object] = {}

    async def fake_enrich(*args: object, **kwargs: object) -> list[DeclarationTaricEnrichment]:
        captured.update(kwargs)
        return []

    monkeypatch.setattr(pipeline_module, "enrich_approved_declaration_taric_lines", fake_enrich)
    line = NormalizedDeclarationLine(
        line_id="decl-line-provisional-wire",
        source_line_id="source-line-provisional-wire",
        description="HDPE",
        hs_code="3901209000",
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
    )

    await BatchDecisionPipeline()._enrich_taric_lines(
        [line],
        workbenches=[workbench],
        job=BatchJob(job_id="provisional-wire"),
        bundle=DocumentBundle(),
        taric_risk_provider=None,
        regulatory_context=TaricRegulatoryContext(),
    )

    assert captured["include_provisional"] is True


def test_skipped_taric_never_leaves_a_valuation_duty_as_authoritative() -> None:
    """Pending classification with no TARIC object still clears resolved duty."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="set9-line-1",
        description="Expanded perlite",
        customs_value=315.0,
        duty_rate=0.0,
        duty_amount=0.0,
        duty_treatment_basis="EU_TR_CUSTOMS_UNION_ATR",
        duty_treatment_review_required=False,
        duty_treatment_result=DutyTreatmentResult(
            line_id="set9-line-1",
            route="customs_union",
            status="selected",
            duty_rate=0.0,
            duty_amount=0.0,
            treatment_basis="EU_TR_CUSTOMS_UNION_ATR",
            review_required=False,
        ),
        missing_information=["package.package_count"],
    )

    _clear_duty_when_taric_enrichment_skipped([item], [])

    assert item.duty_rate is None
    assert item.duty_amount is None
    assert item.duty_treatment_basis == "UNRESOLVED_DUTY_RATE"
    assert item.duty_treatment_review_required is True
    assert item.duty_treatment_result is not None
    assert item.duty_treatment_result.status == "requires_review"
    assert item.duty_treatment_result.treatment_basis == "UNRESOLVED_DUTY_RATE"
    assert "taric_duty" in item.missing_information


def test_approved_taric_calculation_keeps_source_version_and_timestamp() -> None:
    """A final duty amount inherits the exact checked TARIC source metadata."""

    checked_at = datetime(2020, 10, 2, 12, tzinfo=UTC)
    item = ProcessedLineItem(
        line_number=1,
        line_id="set8-line-approved",
        description="Phosphoric acid",
        customs_value=70021.32,
    )
    source_status = TaricReviewComponentStatus(
        status="checked",
        source="synthetic_taric_fixture",
        source_version="set8-2020-10-02",
        source_retrieved_at=checked_at,
    )
    enrichment = DeclarationTaricEnrichment(
        line_id="set8-line-approved",
        taric_code="2809200010",
        origin_country="CN",
        regulatory_context=TaricRegulatoryContext(
            effective_date=date(2020, 10, 2),
            origin_country="CN",
            destination_country="BG",
            customs_procedure="4000",
            preference="none",
        ),
        mfn_duty_rate=5.5,
        status="checked",
        component_statuses=TaricReviewComponentStatuses(
            primary_measure_discovery=source_status,
            measure_conditions=source_status,
            duty_expression=source_status,
            ntm=source_status,
        ),
    )

    BatchDecisionPipeline()._apply_taric_enrichments_to_items([item], [enrichment])

    assert item.duty_rate == 5.5
    assert item.duty_amount == pytest.approx(3851.1726)
    calculation = enrichment.component_statuses.calculation
    assert calculation.status == "checked"
    assert calculation.source == "synthetic_taric_fixture"
    assert calculation.source_version == "set8-2020-10-02"
    assert calculation.source_retrieved_at == checked_at


def test_lookup_failed_with_official_rate_still_stores_percent() -> None:
    """Measures XML can yield a % even when supplemental TARIC lookups failed."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="cn-line-1",
        description="Passenger car",
        customs_value=10000.0,
        duty_rate=None,
    )
    enrichment = DeclarationTaricEnrichment(
        line_id="cn-line-1",
        taric_code="8703809000",
        origin_country="CN",
        mfn_duty_rate=6.5,
        effective_duty_rate=6.5,
        status="lookup_failed",
        failure_reason="Retry TARIC/NTM enrichment",
        applicability_status="resolved",
    )

    BatchDecisionPipeline()._apply_taric_enrichments_to_items([item], [enrichment])

    assert item.duty_rate is None
    assert item.candidate_duty_rate == 6.5
    assert item.duty_amount is None
    assert enrichment.component_statuses.calculation.status == "not_checked"


def test_lookup_failed_without_rate_stays_empty() -> None:
    item = ProcessedLineItem(
        line_number=1,
        line_id="cn-line-2",
        description="Passenger car",
        customs_value=10000.0,
        duty_rate=6.5,
    )
    enrichment = DeclarationTaricEnrichment(
        line_id="cn-line-2",
        taric_code="8703809000",
        origin_country="CN",
        status="lookup_failed",
        failure_reason="TARIC duty lookup failed",
    )

    BatchDecisionPipeline()._apply_taric_enrichments_to_items([item], [enrichment])

    assert item.duty_rate is None
    assert item.duty_amount is None
    assert "taric_duty" in item.missing_information


def test_provider_report_references_persisted_extraction_runs_and_versions() -> None:
    """The extraction report row points to the same durable trace contracts."""

    traces = [
        ExtractionRunTrace(
            run_id="run-complete",
            document_id="doc-1",
            schema_document_type=DocumentType.COMMERCIAL_INVOICE,
            schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            provider="FakeProvider",
            model_id="fake-model",
            prompt_version="prompt-v1",
            extractor_version="extractor-v1",
            input_character_count=10,
            input_page_count=1,
            terminal_status=ExtractionRunStatus.COMPLETE,
        ),
        ExtractionRunTrace(
            run_id="run-review",
            prior_run_id="run-complete",
            document_id="doc-1",
            schema_document_type=DocumentType.COMMERCIAL_INVOICE,
            schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            provider="FakeProvider",
            model_id="fake-model",
            prompt_version="prompt-v2",
            extractor_version="extractor-v1",
            input_character_count=10,
            input_page_count=1,
            terminal_status=ExtractionRunStatus.NEEDS_REVIEW,
        ),
        ExtractionRunTrace(
            run_id="run-recovered",
            prior_run_id="run-review",
            document_id="doc-1",
            schema_document_type=DocumentType.COMMERCIAL_INVOICE,
            schema_role=DocumentRole.PRIMARY_GOODS_INVOICE,
            provider="RecoveredProvider",
            model_id="recovered-model",
            prompt_version="prompt-v2",
            extractor_version="extractor-v1",
            input_character_count=10,
            input_page_count=1,
            terminal_status=ExtractionRunStatus.COMPLETE,
        ),
    ]
    report = {
        identity.stage: identity
        for identity in _provider_report(
            DocumentBundle(
                bundle_id="trace-provider-report",
                extraction_run_traces=traces,
            ),
            classifier=None,
            valuation_provider=None,
            origin_provider=None,
            taric_provider=None,
            classification_checked=False,
            valuation_checked=False,
            origin_checked=False,
            taric_checked=False,
        )
    }

    extraction = report["extraction"]
    assert extraction.extraction_run_ids == [trace.run_id for trace in traces]
    assert extraction.prompt_versions == ["prompt-v1", "prompt-v2"]
    assert extraction.extractor_versions == ["extractor-v1"]
    assert extraction.provider == "RecoveredProvider"
    assert extraction.model == "recovered-model"
    assert extraction.terminal_status == ExtractionRunStatus.COMPLETE


class RecordingExpansionProvider:
    """Document-code expansion fake that records attempted inputs."""

    def __init__(self) -> None:
        """Initialize recorded inputs."""

        self.codes: list[str] = []

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Record and expand the SET_1 document CN."""

        _ = language
        self.codes.append(code)
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Polyethylene having a specific gravity of 0.94 or more, other",
                source_document="Bill_of_Lading.pdf",
                confidence=0.9,
            )
        ]


class FakeValuationProvider:
    """Declaration valuation fake used instead of live duty or FX services."""

    async def calculate(
        self,
        valuation_input: object,
        item_info: object,
    ) -> ValuationResult:
        """Return a deterministic Method A valuation result."""

        _ = item_info
        customs_value = Decimal(str(getattr(valuation_input, "base_price")))
        return ValuationResult(
            transaction_value=customs_value,
            currency=str(getattr(valuation_input, "currency")),
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=customs_value,
        )


@pytest.mark.asyncio
async def test_decision_pipeline_result_exposes_line_groups() -> None:
    """Pipeline results expose deterministic groups built from classified lines."""

    result = await _run_set1_pipeline()

    assert len(result.line_groups) == 1
    group = result.line_groups[0]
    assert group.grouping_code_source is DeclarationLineGroupingCodeSource.SELECTED_TARIC
    assert group.grouping_code == "3901209000"
    assert group.line_ids == [result.normalized_lines[0].line_id]
    assert [line.line_id for line in group.lines] == group.line_ids
    assert group.lines[0].hs_code == "3901209000"
    assert group.group_id.startswith("dlrg-")
    assert group.total_value == Decimal("25712.50")
    assert group.currency == "EUR"
    report = {identity.stage: identity for identity in result.provider_report}
    assert set(report) == {"ocr", "extraction", "classification", "valuation", "origin", "taric"}
    assert report["classification"].provider == "FakeClassifier"
    assert report["valuation"].provider == "FakeValuationProvider"
    assert all(identity.model for identity in result.provider_report)


@pytest.mark.asyncio
async def test_pipeline_classifies_identical_product_rows_once_per_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Packaging, quantity, and price differences must not duplicate classification calls."""

    lines = [
        NormalizedDeclarationLine(
            line_id="decl-phosphoric-001",
            source_line_id="invoice-row-001",
            sku="PA-85-FG",
            description="Phosphoric acid 85% food grade",
            quantity=24_000,
            unit="KGM",
            package_count="20",
            package_type="IBCs",
            value="16800.00",
            currency="USD",
            supplier="Synthetic Chemicals Ltd",
            hs_code="28092000",
        ),
        NormalizedDeclarationLine(
            line_id="decl-phosphoric-002",
            source_line_id="invoice-row-002",
            sku="PA-85-FG",
            description="Phosphoric acid 85% food grade",
            quantity=25_000,
            unit="KGM",
            package_count="21",
            package_type="IBCs",
            value="18000.00",
            currency="USD",
            supplier="Synthetic Chemicals Ltd",
            hs_code="28092000",
        ),
    ]
    monkeypatch.setattr(
        pipeline_module,
        "normalize_declaration_lines",
        lambda *_args, **_kwargs: DeclarationLineNormalizationResult(
            lines=lines,
            source_line_ids_in_scope=tuple(line.source_line_id for line in lines),
        ),
    )
    classifier = FakeClassifier(hostalen_classification_result(selected_code="2809200000"))
    expansion_provider = RecordingExpansionProvider()
    pipeline = BatchDecisionPipeline()
    pipeline._determine_origin_preferences = AsyncMock(return_value=[])
    pipeline._value_declaration_lines = AsyncMock(return_value=None)
    pipeline._enrich_taric_lines = AsyncMock(return_value=[])

    result = await pipeline.run(
        job=BatchJob(job_id="grouped-phosphoric-acid"),
        document_bundle=DocumentBundle(bundle_id="grouped-phosphoric-acid"),
        classifier=classifier,
        document_code_expansion_provider=expansion_provider,
    )

    assert len(classifier.items) == 1
    assert expansion_provider.codes == ["28092000"]
    assert [workbench.line_id for workbench in result.classification_workbenches] == [
        "decl-phosphoric-001",
        "decl-phosphoric-002",
    ]
    first, second = result.classification_workbenches
    assert first.classification_group_id == second.classification_group_id
    assert first.classification_group_id is not None
    assert first.classification_group_member_line_ids == [
        "decl-phosphoric-001",
        "decl-phosphoric-002",
    ]
    assert first.candidates == second.candidates
    assert first.gir_reasoning == second.gir_reasoning
    assert first.classification_evidence_dossier == second.classification_evidence_dossier
    assert first.classification_evidence_dossier is not None
    assert first.classification_evidence_dossier.line_id == first.classification_group_id
    dossier_fact_values = {
        fact.value for fact in first.classification_evidence_dossier.facts
    }
    assert {"24000 KGM", "25000 KGM"} <= dossier_fact_values
    assert len(result.line_groups) == 1
    assert result.line_groups[0].line_ids == ["decl-phosphoric-001", "decl-phosphoric-002"]
    assert [line.source_line_id for line in result.normalized_lines] == [
        "invoice-row-001",
        "invoice-row-002",
    ]
    assert [line.quantity for line in result.normalized_lines] == [24_000, 25_000]
    assert [line.value for line in result.normalized_lines] == ["16800.00", "18000.00"]
    assert [line.currency for line in result.normalized_lines] == ["USD", "USD"]
    assert [item.source_line_id for item in result.processed_items] == [
        "invoice-row-001",
        "invoice-row-002",
    ]
    assert [item.quantity for item in result.processed_items] == [24_000, 25_000]
    assert [item.invoice_value for item in result.processed_items] == [16800.0, 18000.0]


@pytest.mark.parametrize("conflict_field", ["sku", "manufacturer", "composition"])
def test_preclassification_groups_split_material_product_identity_conflicts(
    conflict_field: str,
) -> None:
    """SKU, manufacturer, and composition conflicts split and explain groups."""

    lines: list[NormalizedDeclarationLine] = []
    for index, value in enumerate(("alpha", "beta"), start=1):
        line_kwargs: dict[str, object] = {}
        evidence_kwargs: dict[str, object] = {}
        if conflict_field == "sku":
            line_kwargs["sku"] = value
        else:
            evidence_kwargs[conflict_field] = value
        lines.append(
            NormalizedDeclarationLine(
                line_id=f"decl-conflict-{index}",
                source_line_id=f"invoice-conflict-{index}",
                description="Phosphoric acid food grade",
                supplier="Synthetic Chemicals Ltd",
                hs_code="28092000",
                classification_evidence=ClassificationEvidenceProfile(
                    line_id=f"decl-conflict-{index}",
                    **evidence_kwargs,
                ),
                **line_kwargs,
            )
        )

    forward = group_declaration_lines_for_classification(lines)
    reversed_order = group_declaration_lines_for_classification(list(reversed(lines)))

    assert len(forward) == 2
    assert [group.group_id for group in forward] == [group.group_id for group in reversed_order]
    assert [group.line_ids for group in forward] == [group.line_ids for group in reversed_order]
    assert all(group.review_required for group in forward)
    assert all(
        any(conflict_field in reason for reason in group.review_reasons)
        for group in forward
    )


@pytest.mark.asyncio
async def test_decision_pipeline_empty_lines_exposes_empty_line_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty normalized declaration line list produces an empty group list."""

    def fail_if_constructed() -> None:
        raise AssertionError("empty packets must not initialize an LLM classifier")

    monkeypatch.setattr(pipeline_module, "TARICClassifier", fail_if_constructed)

    result = await BatchDecisionPipeline().run(
        job=BatchJob(job_id="empty-pipeline"),
        document_bundle=DocumentBundle(bundle_id="empty-bundle"),
        document_code_expansion_provider=FakeExpansionProvider(),
        valuation_provider=FakeValuationProvider(),
    )

    assert result.normalized_lines == []
    assert result.classification_workbenches == []
    assert result.line_groups == []
    assert result.processed_items == []
    report = {identity.stage: identity for identity in result.provider_report}
    for stage in ("classification", "valuation", "origin", "taric"):
        assert report[stage].provider == "not_checked"
        assert report[stage].model == "not_checked"


def test_pipeline_preserves_source_hs_when_selected_candidate_is_placeholder() -> None:
    """Generic selected placeholders must not overwrite source HS evidence."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-390410",
        source_line_id="goods-390410",
        description="PVC INOVYN 267RD",
        hs_code="390410",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-390410",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="390410",
                    source_document="commercial_invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    usable_for=["classification"],
                    source_reliability_for_field="high",
                    evidence_strength="decisive",
                )
            ],
        ),
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        source_hs_code="390410",
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="0000000000",
                description="Unknown placeholder",
                source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
                reasoning="Mock classifier did not resolve a declarable code.",
                selected=True,
            ),
            DeclarationClassificationCandidate(
                rank=2,
                taric_code="390410",
                description="Source HS subheading",
                source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED,
                reasoning="Code was extracted from source documents.",
            ),
        ],
        confidence=ConfidenceLevel.LOW,
    )

    updated_lines = _lines_with_selected_classification([line], [workbench])
    item = _processed_item_from_declaration(
        updated_lines[0],
        workbench=workbench,
        origin=None,
        line_number=1,
        job=BatchJob(job_id="placeholder-source-hs"),
    )

    assert updated_lines[0].hs_code == "390410"
    assert item.taric_code == "390410"
    assert item.source_identity_sha256 is not None
    assert len(item.source_identity_sha256) == 64
    assert item.reviewer_candidate_code == "0000000000"
    assert item.classification_candidate_confirmed is False


@pytest.mark.parametrize(
    ("update", "changed_value"),
    [
        ("quantity", 2.0),
        ("value", "25.00"),
        ("currency", "USD"),
        ("unit", "kg"),
        ("origin_country", "DE"),
    ],
)
def test_source_identity_changes_for_each_persisted_extracted_field(
    update: str,
    changed_value: object,
) -> None:
    line = NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="goods-001",
        description="Synthetic pump",
        quantity=1.0,
        value="10.00",
        currency="EUR",
        unit="pcs",
        origin_country="BG",
    )

    changed = line.model_copy(update={update: changed_value})

    assert _source_identity_sha256(changed) != _source_identity_sha256(line)


def test_source_identity_ignores_normalized_line_ids() -> None:
    line = NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="goods-001",
        description="Synthetic pump",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-001"
        ),
    )
    renumbered = line.model_copy(
        update={
            "line_id": "decl-line-002",
            "classification_evidence": line.classification_evidence.model_copy(
                update={"line_id": "decl-line-002"}
            ),
        }
    )

    assert _source_identity_sha256(renumbered) == _source_identity_sha256(line)


def test_pipeline_does_not_promote_review_only_bill_of_lading_hs_code() -> None:
    """Audit-only B/L codes cannot replace a selected generic TARIC candidate."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-review-only-bol",
        source_line_id="goods-review-only-bol",
        description="HDPE resin",
        hs_code="39012090",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-review-only-bol",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="39012090",
                    source_document="bill_of_lading.pdf",
                    document_type=DocumentType.BILL_OF_LADING,
                    usable_for=["review_only"],
                    source_reliability_for_field="review_only",
                    evidence_strength="audit_only",
                )
            ],
        ),
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        source_hs_code=line.hs_code,
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="3901200000",
                description="Polyethylene in primary forms",
                source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
                reasoning="Selected from primary invoice goods evidence.",
                selected=True,
            )
        ],
        confidence=ConfidenceLevel.MEDIUM,
    )

    assert classification_eligible_line_hs_code(line) is None
    assert "39012090" not in {
        candidate.taric_code
        for candidate in _candidates_for_result(
            line,
            hostalen_classification_result(),
            document_code_expansions=[],
        )
    }
    updated_line = _lines_with_selected_classification([line], [workbench])[0]
    item = _processed_item_from_declaration(
        updated_line,
        workbench=workbench,
        origin=None,
        line_number=1,
        job=BatchJob(job_id="review-only-bol-fallback"),
    )

    assert updated_line.hs_code == "3901200000"
    assert item.taric_code == "3901200000"
    assert _commodity_code(line, None, None) is None


def test_default_bill_of_lading_hs_metadata_is_not_classification_eligible() -> None:
    """Default-constructed B/L code evidence remains review-only by policy."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-default-bol-code",
        source_line_id="goods-default-bol-code",
        description="HDPE resin",
        hs_code="39012090",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-default-bol-code",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="39012090",
                    document_type=DocumentType.BILL_OF_LADING,
                )
            ],
        ),
    )

    assert line.classification_evidence is not None
    document_code = line.classification_evidence.document_hs_codes[0]
    assert document_code.usable_for == ["classification"]
    assert document_code.evidence_strength == "corroborating"
    assert classification_eligible_line_hs_code(line) is None
    assert "39012090" not in {
        candidate.taric_code
        for candidate in _candidates_for_result(
            line,
            hostalen_classification_result(),
            document_code_expansions=[],
        )
    }


@pytest.mark.asyncio
async def test_default_bill_of_lading_hs_metadata_is_not_expanded() -> None:
    """Default B/L code metadata is not sent to document-code expansion."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-default-bol-expansion",
        source_line_id="goods-default-bol-expansion",
        description="HDPE resin",
        hs_code="39012090",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-default-bol-expansion",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="39012090",
                    document_type=DocumentType.BILL_OF_LADING,
                )
            ],
        ),
    )
    expansion_provider = RecordingExpansionProvider()

    workbench = await classify_declaration_line(
        line,
        classifier=FakeClassifier(hostalen_classification_result()),
        document_code_expansion_provider=expansion_provider,
    )

    assert expansion_provider.codes == []
    assert "39012090" not in {candidate.taric_code for candidate in workbench.candidates}
    assert "3901209000" not in {
        candidate.taric_code
        for candidate in workbench.candidates
        if candidate.source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
    }


@pytest.mark.asyncio
async def test_classified_lines_clear_review_only_bol_hs_code_without_selection() -> None:
    """Audit-only B/L source codes do not leak into post-classification consumers."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-review-only-bol-no-selection",
        source_line_id="goods-review-only-bol-no-selection",
        description="HDPE resin",
        hs_code="39012090",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-review-only-bol-no-selection",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="39012090",
                    source_document="bill_of_lading.pdf",
                    document_type=DocumentType.BILL_OF_LADING,
                    usable_for=["review_only"],
                    source_reliability_for_field="review_only",
                    evidence_strength="audit_only",
                )
            ],
        ),
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        source_hs_code=line.hs_code,
        candidates=[],
        confidence=ConfidenceLevel.LOW,
    )

    assert classification_eligible_line_hs_code(line) is None
    updated_line = _lines_with_selected_classification([line], [workbench])[0]

    assert updated_line.hs_code is None
    groups = group_declaration_lines_for_review([updated_line], [workbench])
    assert groups[0].grouping_code_source is DeclarationLineGroupingCodeSource.NO_CODE
    assert groups[0].grouping_code is None

    origin_preferences = await BatchDecisionPipeline()._determine_origin_preferences(
        [updated_line],
        job=BatchJob(job_id="review-only-bol-cleared"),
        bundle=DocumentBundle(),
        rule_provider=None,
    )
    assert origin_preferences == []

    valuation_input = declaration_valuation_input_from_lines(
        [updated_line],
        DeclarationValuationShipmentInput(
            shipment_id="review-only-bol-cleared",
            invoice_date=date(2026, 1, 1),
            currency="EUR",
        ),
    )
    assert valuation_input.lines[0].taric_code is None


def test_pipeline_preserves_validated_bill_of_lading_hs_code_fallback() -> None:
    """Explicitly validated B/L codes remain eligible for placeholder fallback."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-validated-bol",
        source_line_id="goods-validated-bol",
        description="HDPE resin",
        hs_code="39012090",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-validated-bol",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="39012090",
                    source_document="bill_of_lading.pdf",
                    document_type=DocumentType.BILL_OF_LADING,
                    usable_for=["classification"],
                    shipment_match_status="linked",
                    source_reliability_for_field="high",
                    evidence_strength="decisive",
                )
            ],
        ),
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        source_hs_code=line.hs_code,
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="3901200000",
                description="Polyethylene in primary forms",
                source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
                reasoning="Selected from primary invoice goods evidence.",
                selected=True,
            )
        ],
        confidence=ConfidenceLevel.MEDIUM,
    )

    assert classification_eligible_line_hs_code(line) == "39012090"
    updated_line = _lines_with_selected_classification([line], [workbench])[0]
    assert updated_line.hs_code == "39012090"


def test_trace_prefers_selected_workbench_code_over_source_fallback() -> None:
    """Decision traces report a reclassified workbench code, not stale product-master data."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-product-master-reclassified",
        source_line_id="goods-product-master-reclassified",
        description="Portable computer",
        hs_code="8471300000",
        product_master_match=ProductMasterMatch(
            sku="LAPTOP-001",
            description="Portable computer",
            score=0.98,
            matched_by="sku",
            taric_code="8471300000",
        ),
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-product-master-reclassified",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="8471300000",
                    source_document="commercial_invoice.pdf",
                    document_type=DocumentType.COMMERCIAL_INVOICE,
                    usable_for=["classification"],
                    source_reliability_for_field="high",
                    evidence_strength="decisive",
                )
            ],
        ),
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="8471410000",
                description="Portable computers",
                source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
                reasoning="Reclassified after reviewing product attributes.",
                selected=True,
            )
        ],
        confidence=ConfidenceLevel.HIGH,
    )

    assert _selected_taric_code(line, workbench) == "8471410000"


def test_pipeline_does_not_promote_selected_8_digit_document_code() -> None:
    """A selected 8-digit document code remains evidence, not a filing TARIC."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-soap",
        source_line_id="goods-soap",
        description="Soap Noodles 80/20",
        hs_code="34012090",
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        source_hs_code=line.hs_code,
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="34012030",
                description="Document-supplied historical CN",
                source=DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED,
                reasoning="Printed on bill of lading.",
                selected=True,
            ),
            DeclarationClassificationCandidate(
                rank=2,
                taric_code="3401209000",
                description="Soap in other forms: Other",
                source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
                reasoning="Candidate requiring reviewer approval.",
            ),
        ],
        confidence=ConfidenceLevel.MEDIUM,
    )

    updated_lines = _lines_with_selected_classification([line], [workbench])

    assert updated_lines[0].hs_code == "34012090"


def test_pipeline_promotes_selected_generic_taric_without_source_hs() -> None:
    """A selected generic 10-digit TARIC still needs to flow when no source HS exists."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-eps",
        source_line_id="goods-eps",
        description="EPS grade A",
    )
    workbench = DeclarationClassificationWorkbench(
        line_id=line.line_id,
        source_line_id=line.source_line_id,
        description=line.description,
        source_hs_code=None,
        candidates=[
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="3903110000",
                description="Expandable polystyrene, in primary forms",
                source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
                reasoning="Offline replay selected the EPS heading placeholder.",
                selected=True,
            )
        ],
        confidence=ConfidenceLevel.HIGH,
    )

    updated_lines = _lines_with_selected_classification([line], [workbench])
    item = _processed_item_from_declaration(
        updated_lines[0],
        workbench=workbench,
        origin=None,
        line_number=1,
        job=BatchJob(job_id="generic-placeholder-without-source"),
    )

    assert updated_lines[0].hs_code == "3903110000"
    assert item.taric_code == "3903110000"
    assert item.reviewer_candidate_code == "3903110000"
    assert item.classification_candidate_confirmed is False


@pytest.mark.asyncio
async def test_batch_job_state_exposes_decision_line_groups() -> None:
    """Unbound legacy results retain line groups in history, requiring refresh."""

    processor = BatchProcessor(
        requests_per_minute=999,
        declaration_classifier=FakeClassifier(hostalen_classification_result()),
        document_code_expansion_provider=FakeExpansionProvider(),
        declaration_valuation_provider=FakeValuationProvider(),
    )
    processor.extractor.extract_items = AsyncMock(
        side_effect=AssertionError("document-bundle route must not call legacy extraction")
    )
    processor.classifier.classify_item = AsyncMock(
        side_effect=AssertionError("document-bundle route must not call legacy classification")
    )
    processor.valuator.extract_supporting_context = AsyncMock(
        side_effect=AssertionError("document-bundle route must not extract supporting context")
    )
    job_id = "set1-line-groups"
    processor.jobs[job_id] = BatchJob(job_id=job_id)

    await processor._process_job(job_id, _uploaded_invoice(hostalen_document_bundle()))

    job = processor.get_job(job_id)
    assert job is not None
    assert job.status == JobStatus.AWAITING_REVIEW
    assert job.decision_outputs_stale
    assert job.declaration_line_groups == []
    archive = job.decision_output_history[-1]
    assert len(archive.groups) == 1
    assert archive.groups[0].line_ids == [
        archive.normalized_lines[0].line_id
    ]
    assert archive.groups[0].grouping_code == "3901209000"

    snapshot = next(
        snapshot for snapshot in processor.snapshot_jobs() if snapshot.job_id == job_id
    )
    serialized = snapshot.model_dump(mode="json")
    assert serialized["decision_output_history"][-1]["groups"][0]["line_ids"] == ["decl-line-001"]
    assert serialized["decision_output_history"][-1]["groups"][0]["grouping_code"] == "3901209000"


async def _run_set1_pipeline() -> BatchDecisionPipelineResult:
    return await BatchDecisionPipeline().run(
        job=BatchJob(job_id="set1-pipeline"),
        document_bundle=hostalen_document_bundle(),
        classifier=FakeClassifier(hostalen_classification_result()),
        document_code_expansion_provider=FakeExpansionProvider(),
        valuation_provider=FakeValuationProvider(),
    )


def _uploaded_invoice(bundle: DocumentBundle) -> UploadedInvoice:
    return UploadedInvoice(
        filename="set1.pdf",
        file_type="pdf",
        raw_content=b"%PDF synthetic",
        ocr_verified=True,
        document_bundle=bundle,
        document_validation_report=DocumentValidationReport(
            status=DocumentValidationStatus.PASS,
            can_process=True,
        ),
    )
