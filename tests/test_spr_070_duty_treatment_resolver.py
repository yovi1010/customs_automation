"""SPR-070 deterministic duty-treatment resolver tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from customs_assistant.batch.decision_pipeline import (
    _apply_duty_treatment_resolution,
    _duty_treatment_country_from_bundle,
    _origin_movement_evidence_from_bundle,
    duty_lookup_context,
)
from customs_assistant.batch.document_intelligence.models import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    IncotermDeclarationFacts,
    TransportDeclarationFacts,
)
from customs_assistant.batch.duty_treatment import (
    DUTY_TREATMENT_REVIEW,
    EU_TR_CUSTOMS_UNION_ATR,
    MFN_DUTY,
    PREFERENTIAL_AGREEMENT,
    UNRESOLVED_DUTY_RATE,
    DutyTreatmentResolverInput,
    customs_union_duty_lookup_country,
    resolve_duty_treatment,
)
from customs_assistant.batch.filing_readiness import update_filing_readiness
from customs_assistant.batch.models import BatchJob, OriginEvidenceAttachment, ProcessedLineItem
from customs_assistant.batch.origin_results import DutyTreatmentResult
from customs_assistant.batch.valuation import _duty_treatment_country_for_item
from customs_assistant.core.models import EvidenceProvenance, ValuationResult

_DEFAULT_DUTY_RATE = object()


def _resolver_input(
    *,
    dispatch_country: str | None = "Turkiye",
    origin_country: str | None = "DE",
    taric_code: str = "3901209000",
    proof_types: list[str] | None = None,
    selected_agreement: str | None = None,
    preference_eligible: bool = False,
    customs_value: Decimal = Decimal("1000"),
    default_duty_rate: Decimal | None | object = _DEFAULT_DUTY_RATE,
    official_customs_union_measure: bool = False,
) -> DutyTreatmentResolverInput:
    """Return baseline resolver input for industrial polyethylene imports."""

    if default_duty_rate is _DEFAULT_DUTY_RATE:
        resolved_default_duty = Decimal("0") if official_customs_union_measure else Decimal("6.5")
    else:
        resolved_default_duty = default_duty_rate
    return DutyTreatmentResolverInput(
        line_id="spr-070-line",
        taric_code=taric_code,
        declaration_date=date(2026, 6, 20),
        import_member_state="EU",
        dispatch_country=dispatch_country,
        non_preferential_origin=origin_country,
        proof_types=proof_types or [],
        selected_agreement=selected_agreement,
        preference_eligible=preference_eligible,
        customs_value=customs_value,
        default_duty_rate=resolved_default_duty if isinstance(resolved_default_duty, Decimal) else None,
        taric_measure_type_id=106 if official_customs_union_measure else None,
        taric_measure_description="Customs Union Duty" if official_customs_union_measure else None,
        taric_measure_regulation_id="D0142/96" if official_customs_union_measure else None,
        measure_source="fixture-2026-06-20",
    )


def test_turkiye_dispatch_with_atr_resolves_zero_customs_union_duty() -> None:
    """Industrial CN 3901209000 with valid A.TR resolves to 0% customs-union duty."""

    result = resolve_duty_treatment(
        _resolver_input(proof_types=["A.TR"], official_customs_union_measure=True)
    )

    assert result.duty_rate == Decimal("0")
    assert result.duty_amount == Decimal("0.00")
    assert result.treatment_basis == EU_TR_CUSTOMS_UNION_ATR
    assert result.route == "customs_union"
    assert result.review_required is False
    assert "A.TR/free-circulation evidence" in result.evidence_used
    assert "taric_measure_type=106" in result.evidence_used
    assert "taric_measure_regulation=D0142/96" in result.evidence_used


def test_turkiye_atr_without_official_customs_union_measure_requires_manual_review() -> None:
    """A.TR does not silently grant 0% duty without an official TARIC measure."""

    result = resolve_duty_treatment(
        _resolver_input(taric_code="0101210000", proof_types=["A.TR"])
    )

    assert result.duty_rate == Decimal("6.5")
    assert result.duty_amount == Decimal("65.00")
    assert result.treatment_basis == DUTY_TREATMENT_REVIEW
    assert result.route == "customs_union"
    assert result.status == "requires_review"
    assert result.review_required is True
    assert result.required_actions == ["duty_treatment_review", "manual_treatment_review"]
    assert result.movement_free_circulation_document == "A.TR"
    assert result.duty_rate_mfn == Decimal("6.5")
    assert result.duty_rate_preferential == Decimal("0")
    assert result.duty_due_provisional == Decimal("65.00")
    assert result.duty_due_final is None
    assert result.why_not_preferential is not None
    assert "no official zero-rate TARIC customs-union duty measure" in result.why_not_preferential
    assert "A.TR/free-circulation evidence" in result.evidence_used


def test_atr_belgian_origin_keeps_nonpreferential_origin_and_mfn_fallback() -> None:
    """A.TR treatment review is separate from Belgian product origin and MFN fallback."""

    result = resolve_duty_treatment(
        _resolver_input(
            origin_country="BE",
            proof_types=["A.TR"],
            default_duty_rate=Decimal("6.5"),
        )
    )

    assert result.non_preferential_origin_country == "BE"
    assert result.preferential_origin_country is None
    assert result.movement_free_circulation_document == "A.TR"
    assert result.preference_claimed is True
    assert result.preference_available is False
    assert result.preference_needs_review is True
    assert result.route == "customs_union"
    assert result.duty_rate_mfn == Decimal("6.5")
    assert result.duty_rate_preferential == Decimal("0")
    assert result.duty_due_provisional == Decimal("65.00")


def test_china_origin_ordinary_duty_has_no_preference_fields() -> None:
    """China certificate/invoice origin finalizes country while ordinary duty applies."""

    result = resolve_duty_treatment(
        _resolver_input(
            dispatch_country="China",
            origin_country="CN",
            taric_code="2809200010",
            default_duty_rate=Decimal("5.5"),
            customs_value=Decimal("41859"),
        )
    )

    assert result.route == "ordinary_duty"
    assert result.status == "selected"
    assert result.non_preferential_origin_country == "CN"
    assert result.preference_claimed is False
    assert result.preference_available is False
    assert result.preference_needs_review is False
    assert result.duty_rate_mfn == Decimal("5.5")
    assert result.duty_due_final == Decimal("2302.25")


def test_mexico_agreement_context_is_claimed_but_not_available_without_evidence() -> None:
    """FTA context is auditable separately from available preferential proof."""

    result = resolve_duty_treatment(
        _resolver_input(
            dispatch_country="Mexico",
            origin_country="MX",
            selected_agreement="eu_mexico",
            preference_eligible=False,
            default_duty_rate=Decimal("0"),
        )
    )

    assert result.route == "ordinary_duty"
    assert result.non_preferential_origin_country == "MX"
    assert result.preference_claimed is True
    assert result.preference_available is False
    assert result.preference_needs_review is True
    assert result.duty_rate_mfn == Decimal("0")


def test_turkiye_dispatch_without_atr_keeps_default_with_explicit_review_reason() -> None:
    """Default duty is explicit and review-required when A.TR evidence is missing."""

    result = resolve_duty_treatment(_resolver_input())

    assert result.duty_rate == Decimal("6.5")
    assert result.duty_amount == Decimal("65.00")
    assert result.treatment_basis == MFN_DUTY
    assert result.review_required is True
    assert result.why_not_preferential == "A.TR/free-circulation evidence missing."
    assert result.required_actions == ["atr_free_circulation_evidence"]


def test_albania_origin_does_not_drive_preference_when_atr_movement_applies() -> None:
    """Product origin AL does not become a preference proof; A.TR movement is separate."""

    result = resolve_duty_treatment(
        _resolver_input(
            origin_country="AL",
            proof_types=["A.TR"],
            official_customs_union_measure=True,
        )
    )

    assert result.treatment_basis == EU_TR_CUSTOMS_UNION_ATR
    assert result.duty_rate == Decimal("0")
    assert any("non_preferential_origin=AL" in value for value in result.evidence_used)
    assert "A.TR movement/free-circulation treatment" in (result.why_not_preferential or "")


def test_ambiguous_origin_with_valid_atr_can_resolve_duty_while_origin_reviews() -> None:
    """A.TR can resolve duty treatment even when product origin remains ambiguous."""

    result = resolve_duty_treatment(
        _resolver_input(
            origin_country=None,
            proof_types=["A.TR"],
            official_customs_union_measure=True,
        )
    )

    assert result.treatment_basis == EU_TR_CUSTOMS_UNION_ATR
    assert result.duty_rate == Decimal("0")
    assert result.review_required is False


def test_selected_preferential_agreement_resolves_zero_duty_without_atr() -> None:
    """Filing-ready preferential origin remains selected without A.TR evidence."""

    result = resolve_duty_treatment(
        _resolver_input(
            dispatch_country="United Kingdom",
            origin_country="GB",
            proof_types=["statement_on_origin"],
            selected_agreement="EU-UK Trade and Cooperation Agreement",
            preference_eligible=True,
            default_duty_rate=None,
        )
    )

    assert result.duty_rate == Decimal("0")
    assert result.duty_amount == Decimal("0.00")
    assert result.treatment_basis == PREFERENTIAL_AGREEMENT
    assert result.route == "preferential_agreement"
    assert result.review_required is False
    assert (
        "selected_agreement=EU-UK Trade and Cooperation Agreement"
        in result.evidence_used
    )


def test_selected_agreement_without_ready_preference_uses_default_duty() -> None:
    """Agreement context alone does not silently grant preferential duty."""

    result = resolve_duty_treatment(
        _resolver_input(
            dispatch_country="United Kingdom",
            origin_country="GB",
            proof_types=["statement_on_origin"],
            selected_agreement="EU-UK Trade and Cooperation Agreement",
            preference_eligible=False,
            default_duty_rate=Decimal("6.5"),
        )
    )

    assert result.duty_rate == Decimal("6.5")
    assert result.duty_amount == Decimal("65.00")
    assert result.treatment_basis == MFN_DUTY
    assert result.route == "ordinary_duty"
    assert result.review_required is False
    assert (
        "selected_agreement=EU-UK Trade and Cooperation Agreement"
        in result.evidence_used
    )


def test_unresolved_default_duty_blocks_without_silent_fallback() -> None:
    """Unresolved duty rate leaves amount unset and requires treatment review."""

    result = resolve_duty_treatment(
        _resolver_input(proof_types=[], default_duty_rate=None)
    )

    assert result.duty_rate is None
    assert result.duty_amount is None
    assert result.treatment_basis == UNRESOLVED_DUTY_RATE
    assert result.review_required is True
    assert "Default duty rate is unresolved" in (result.why_not_preferential or "")


def test_pipeline_mapping_blocks_approval_when_duty_rate_unresolved() -> None:
    """Batch item mapping does not silently keep a fallback when duty is unresolved."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="spr-070-line",
        description="HDPE resin",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=1000,
        duty_treatment_result=DutyTreatmentResult(
            line_id="spr-070-line",
            route="ordinary_duty",
            status="not_selected",
        ),
    )
    result = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method A - Transaction Value",
        duty_rate=None,
        duty_amount=None,
    )

    _apply_duty_treatment_resolution(
        item,
        result,
        job=BatchJob(job_id="spr-070", invoice_date=date(2026, 6, 20)),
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
    update_filing_readiness(item)

    assert item.duty_rate is None
    assert item.duty_amount is None
    assert item.duty_treatment_basis == UNRESOLVED_DUTY_RATE
    assert item.duty_treatment_review_required is True
    assert "duty_treatment_review" in item.missing_information
    assert item.filing_readiness is not None
    assert item.filing_readiness.declaration_ready is False


def test_pipeline_mapping_resolves_atr_attachment_to_zero_duty() -> None:
    """Line-level A.TR evidence drives customs-union treatment before duty review."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="spr-070-atr-attachment",
        description="HDPE resin",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=1000,
        origin_evidence_attachments=[
            OriginEvidenceAttachment(
                attachment_id="atr-attachment",
                filename="ATR.pdf",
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
    result = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method A - Transaction Value",
        duty_rate=Decimal("0"),
        duty_amount=Decimal("0"),
        duty_measure_type_id=106,
        duty_measure_description="Customs Union Duty",
        duty_measure_regulation_id="D0142/96",
    )

    _apply_duty_treatment_resolution(
        item,
        result,
        job=BatchJob(job_id="spr-070", invoice_date=date(2026, 6, 20)),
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

    assert item.duty_rate == 0.0
    assert item.duty_amount == 0.0
    assert item.duty_treatment_basis == EU_TR_CUSTOMS_UNION_ATR
    assert item.duty_treatment_review_required is False
    assert item.duty_treatment_result is not None
    assert "proof=A.TR" in item.duty_treatment_result.evidence_used


def test_atr_movement_evidence_can_be_read_from_document_metadata() -> None:
    """A.TR evidence on customs-document metadata is movement evidence."""

    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="some_helper_custom_doc.pdf",
                document_type=DocumentType.CUSTOMS_DECLARATION,
                role=DocumentRole.SUPPORTING_ORIGIN,
                title="Turkish customs declaration",
                legal_function="A.TR Dolaşım Belgesi (V)",
                provenance=[
                    EvidenceProvenance(
                        source_document="some_helper_custom_doc.pdf",
                        field_path="origin.movement_certificate_type",
                        excerpt="18.01.2024/9925855467 A.TR Dolaşım Belgesi (V)",
                        confidence=0.82,
                    )
                ],
            )
        ]
    )

    evidence = _origin_movement_evidence_from_bundle(bundle)

    assert evidence
    assert evidence[0].value == "A.TR"
    assert evidence[0].evidence_type == "atr"
    assert evidence[0].document_reference == (
        "some_helper_custom_doc.pdf field=origin.movement_certificate_type"
    )


def test_pipeline_mapping_resolves_atr_document_record_to_zero_duty() -> None:
    """A.TR document records drive customs-union treatment without line attachments."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="spr-070-atr-record",
        description="HDPE resin",
        taric_code="3901209000",
        origin_country="DE",
        customs_value=1000,
        missing_information=[
            "agreement_selection",
            "duty_treatment_review",
            "duty_rate_override",
        ],
        duty_treatment_review_required=True,
    )
    result = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method A - Transaction Value",
        duty_rate=Decimal("0"),
        duty_amount=Decimal("0"),
        duty_measure_type_id=106,
        duty_measure_description="Customs Union Duty",
        duty_measure_regulation_id="D0142/96",
    )

    _apply_duty_treatment_resolution(
        item,
        result,
        job=BatchJob(job_id="spr-070", invoice_date=date(2026, 6, 22)),
        bundle=DocumentBundle(
            documents=[
                DocumentRecord(
                    filename="A_TR.pdf",
                    document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                    role=DocumentRole.SUPPORTING_ORIGIN,
                )
            ],
            declaration_facts=DeclarationFactBundle(
                countries=CountryDeclarationFacts(
                    dispatch_country=DeclarationFact(
                        key="country.dispatch_country",
                        category=DeclarationFactCategory.COUNTRY,
                        value="Türkiye",
                    )
                )
            ),
        ),
    )

    assert item.duty_treatment_basis == EU_TR_CUSTOMS_UNION_ATR
    assert item.duty_rate == 0.0
    assert item.duty_amount == 0.0
    assert item.duty_treatment_review_required is False
    assert "agreement_selection" not in item.missing_information
    assert "duty_treatment_review" not in item.missing_information
    assert "duty_rate_override" not in item.missing_information


def test_duty_treatment_country_uses_turkiye_loading_or_incoterm_evidence() -> None:
    """A.TR duty lookup should use Turkey when dispatch is only evident from shipment facts."""

    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="A_TR.pdf",
                document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                role=DocumentRole.SUPPORTING_ORIGIN,
            )
        ],
        declaration_facts=DeclarationFactBundle(
            incoterms=IncotermDeclarationFacts(
                incoterm=DeclarationFact(
                    key="incoterm.incoterm",
                    category=DeclarationFactCategory.INCOTERM,
                    value="FCA ISTANBUL WITH ATR",
                )
            ),
            transport=TransportDeclarationFacts(
                route_from=DeclarationFact(
                    key="transport.route_from",
                    category=DeclarationFactCategory.TRANSPORT,
                    value="Istanbul/Turkey",
                )
            ),
        ),
    )

    assert _duty_treatment_country_from_bundle(bundle) == "TR"


def test_pipeline_mapping_keeps_preferential_agreement_without_atr() -> None:
    """Batch mapping keeps valid preference as zero duty when no A.TR applies."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="spr-070-preference",
        description="Originating product",
        taric_code="3901209000",
        origin_country="GB",
        customs_value=1000,
        preference_eligible=True,
        preference_agreement="EU-UK Trade and Cooperation Agreement",
        duty_treatment_result=DutyTreatmentResult(
            line_id="spr-070-preference",
            route="preferential_agreement",
            status="not_selected",
        ),
    )
    result = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method A - Transaction Value",
        duty_rate=Decimal("6.5"),
        duty_amount=Decimal("65"),
    )

    _apply_duty_treatment_resolution(
        item,
        result,
        job=BatchJob(job_id="spr-070", invoice_date=date(2026, 6, 20)),
        bundle=DocumentBundle(),
    )
    update_filing_readiness(item)

    assert item.duty_rate == 0.0
    assert item.duty_amount == 0.0
    assert item.duty_treatment_basis == PREFERENTIAL_AGREEMENT
    assert item.duty_treatment_review_required is False
    assert "duty_treatment_review" not in item.missing_information
    assert item.duty_treatment_result is not None
    assert (
        "selected_agreement=EU-UK Trade and Cooperation Agreement"
        in item.duty_treatment_result.evidence_used
    )


def test_pipeline_mapping_does_not_apply_agreement_when_preference_unresolved() -> None:
    """Batch mapping does not grant zero duty from agreement name alone."""

    item = ProcessedLineItem(
        line_number=1,
        line_id="spr-070-unresolved-preference",
        description="Unresolved preference product",
        taric_code="3901209000",
        origin_country="GB",
        customs_value=1000,
        preference_eligible=None,
        preference_agreement="EU-UK Trade and Cooperation Agreement",
        duty_treatment_result=DutyTreatmentResult(
            line_id="spr-070-unresolved-preference",
            route="preferential_agreement",
            status="not_selected",
        ),
    )
    result = ValuationResult(
        transaction_value=Decimal("1000"),
        currency="EUR",
        customs_value=Decimal("1000"),
        valuation_method="Method A - Transaction Value",
        duty_rate=Decimal("6.5"),
        duty_amount=Decimal("65"),
    )

    _apply_duty_treatment_resolution(
        item,
        result,
        job=BatchJob(job_id="spr-070", invoice_date=date(2026, 6, 20)),
        bundle=DocumentBundle(),
    )
    update_filing_readiness(item)

    assert item.duty_rate == 6.5
    assert item.duty_amount == 65.0
    assert item.duty_treatment_basis == MFN_DUTY
    assert item.duty_treatment_review_required is False
    assert "duty_treatment_review" not in item.missing_information
    assert item.duty_treatment_result is not None
    assert item.duty_treatment_result.treatment_basis == MFN_DUTY


def test_customs_union_lookup_country_requires_atr_and_tr_dispatch() -> None:
    """A.TR + Türkiye dispatch is the only case that swaps TARIC geography."""

    assert (
        customs_union_duty_lookup_country(
            dispatch_country="TR",
            proof_types=["A.TR"],
        )
        == "TR"
    )
    assert (
        customs_union_duty_lookup_country(
            dispatch_country=None,
            proof_types=["A.TR"],
        )
        is None
    )
    assert (
        customs_union_duty_lookup_country(
            dispatch_country="TR",
            proof_types=["EUR.1"],
        )
        is None
    )
    assert (
        customs_union_duty_lookup_country(
            dispatch_country="CN",
            proof_types=[],
        )
        is None
    )


def test_method_a_lookup_country_uses_bundle_before_treatment_route() -> None:
    """Method A can look up TR without waiting for duty_treatment_result.route."""

    item = ProcessedLineItem(
        line_number=1,
        description="HDPE",
        taric_code="3901209000",
        origin_country="DE",
    )
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="A_TR.pdf",
                document_type=DocumentType.ATR_MOVEMENT_CERTIFICATE,
                role=DocumentRole.SUPPORTING_ORIGIN,
            )
        ],
        declaration_facts=DeclarationFactBundle(
            countries=CountryDeclarationFacts(
                dispatch_country=DeclarationFact(
                    key="country.dispatch_country",
                    category=DeclarationFactCategory.COUNTRY,
                    value="Türkiye",
                )
            )
        ),
    )
    job = BatchJob(job_id="spr-070-lookup", document_bundle=bundle)

    assert item.duty_treatment_result is None
    assert _duty_treatment_country_for_item(item, job) == "TR"
    assert item.origin_country == "DE"


def test_eur1_with_tr_dispatch_does_not_select_customs_union_lookup() -> None:
    """EUR.1 keeps origin lookup even when goods are dispatched from Türkiye."""

    item = ProcessedLineItem(
        line_number=1,
        description="Steel bolts",
        taric_code="7318159500",
        origin_country="GB",
        proof_of_origin="EUR.1",
        preference_eligible=True,
        preference_agreement="EU-UK Trade and Cooperation Agreement",
    )
    bundle = DocumentBundle(
        documents=[
            DocumentRecord(
                filename="EUR1.pdf",
                document_type=DocumentType.EUR1_MOVEMENT_CERTIFICATE,
                role=DocumentRole.SUPPORTING_ORIGIN,
            )
        ],
        declaration_facts=DeclarationFactBundle(
            countries=CountryDeclarationFacts(
                dispatch_country=DeclarationFact(
                    key="country.dispatch_country",
                    category=DeclarationFactCategory.COUNTRY,
                    value="TR",
                )
            )
        ),
    )
    job = BatchJob(job_id="spr-070-eur1", document_bundle=bundle)
    dispatch, proofs = duty_lookup_context(bundle=bundle, item=item)

    assert dispatch == "TR"
    assert _duty_treatment_country_from_bundle(bundle) is None
    assert _duty_treatment_country_for_item(item, job) is None
    assert customs_union_duty_lookup_country(
        dispatch_country=dispatch,
        proof_types=proofs,
    ) is None
