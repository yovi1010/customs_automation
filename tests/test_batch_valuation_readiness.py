"""Regression tests for evidence-based BATCH valuation readiness."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.declaration_valuation import (
    DeclarationValuationShipmentInput,
    value_declaration_lines,
)
from customs_assistant.batch.document_intelligence.models import (
    CountryDeclarationFacts,
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentLink,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    IncotermDeclarationFacts,
    InsuranceAmountSemanticLevel,
    InsuranceEvidence,
    InsuranceMonetaryFact,
    InvoiceDeclarationFacts,
    PartyDeclarationFacts,
    TransportDeclarationFacts,
)
from customs_assistant.batch.models import BatchJob, ItemStatus, ProcessedLineItem, SupportingDocContext
from customs_assistant.batch.origin_results import DutyTreatmentResult
from customs_assistant.batch.valuation import BatchValuator
from customs_assistant.batch.valuation_readiness import build_method_a_evidence_profile
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import EvidenceFact, EvidenceProvenance
from customs_assistant.valuation.calculator import ValuationCalculator
from customs_assistant.valuation.currency_service import CustomsExchangeRateQuote
from customs_assistant.valuation.orchestrator import ValuationOrchestrator
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationValuationChargeDecision,
    DeclarationValuationWorksheet,
)


class FixedCurrencyService:
    """Deterministic currency service for valuation tests."""

    async def get_rate(self, currency: str, invoice_date: date) -> Decimal:
        """Return a fixed exchange rate."""

        _ = invoice_date
        return Decimal("1") if currency == "EUR" else Decimal("1.1")

    async def to_eur(self, amount: Decimal, currency: str, invoice_date: date) -> Decimal:
        """Convert to EUR using the fixed rate."""

        rate = await self.get_rate(currency, invoice_date)
        return amount / rate

    async def get_customs_exchange_rate_quote(
        self,
        currency: str,
        customs_date: date,
        *,
        declaration_currency: str = "EUR",
    ) -> CustomsExchangeRateQuote:
        """Return a deterministic declaration-grade quote."""

        source_rate = await self.get_rate(currency, customs_date)
        return CustomsExchangeRateQuote(
            transaction_currency=currency,
            declaration_currency=declaration_currency,
            requested_customs_date=customs_date,
            customs_reference_date=customs_date,
            observed_source_date=customs_date,
            rate=Decimal("1") / source_rate,
            source="fixed test quote",
            status="available",
        )


class EmptyHistoricalRepository:
    """Historical repository fake that never returns fallback records."""

    async def find_identical(self, criteria: object) -> object | None:
        """Return no identical-goods match."""

        _ = criteria
        return None

    async def find_similar(self, criteria: object) -> object | None:
        """Return no similar-goods match."""

        _ = criteria
        return None


class FixedDutyService:
    """Duty service fake returning an ad-valorem zero rate."""

    def __init__(self) -> None:
        """Initialize call capture."""

        self.calls: list[tuple[str, str]] = []

    async def get_duty_rate_with_warnings(
        self,
        taric_code: str,
        origin_country: str,
    ) -> DutyResult:
        """Return a deterministic duty result."""

        self.calls.append((taric_code, origin_country))
        return DutyResult(rate=0.0)


def test_method_a_readiness_retains_insurance_source_evidence() -> None:
    """Insurance facts remain auditable even though insured value is non-additive."""

    bundle = _set1_bundle()
    source = EvidenceProvenance(
        source_document="insurance-certificate.pdf",
        source_type=DocumentType.INSURANCE_CERTIFICATE.value,
        field_path="insurance.insured_value",
        excerpt="Insured Value: USD 46,044.90",
        page_number=3,
    )
    bundle.valuation_evidence.insurance_documents = [
        InsuranceEvidence(
            insured_value=InsuranceMonetaryFact(
                amount=EvidenceFact(
                    key="insurance.insured_value",
                    value="46,044.90 USD",
                    provenance=[source],
                ),
                currency="USD",
                semantic_level=InsuranceAmountSemanticLevel.INSURED_VALUE,
            )
        )
    ]
    job = _job(document_bundle=bundle)

    profile = build_method_a_evidence_profile(item=_hostalen_item(), job=job)

    assert profile is not None
    assert any(ref.field_path == "insurance.insured_value" for ref in profile.evidence_refs)


def test_method_a_evidence_profile_uses_any_line_item_currency_and_incoterm() -> None:
    """Invoice value, currency, and incoterm flags must look across all lines."""

    bundle = DocumentBundle(
        bundle_id="m5-all-lines",
        documents=[
            DocumentRecord(
                filename="invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
            )
        ],
        primary_goods_document="invoice.pdf",
    )
    job = BatchJob(job_id="m5-all-lines", document_bundle=bundle, trade_direction="import")
    first = ProcessedLineItem(
        line_number=1,
        description="line without commercial terms",
        invoice_value=None,
        currency="",
        incoterm=None,
    )
    second = ProcessedLineItem(
        line_number=2,
        description="line with commercial terms",
        invoice_value=100.0,
        currency="EUR",
        incoterm="FOB",
    )

    first_only = build_method_a_evidence_profile(item=first, job=job)
    assert first_only is not None
    assert first_only.currency_present is False
    assert first_only.incoterm_present is False
    assert first_only.invoice_value_present is False

    profile = build_method_a_evidence_profile(items=[first, second], job=job)
    assert profile is not None
    assert profile.currency_present is True
    assert profile.incoterm_present is True
    assert profile.invoice_value_present is True


@pytest.mark.asyncio
async def test_set_1_like_batch_valuation_infers_method_a_without_sale_for_export_blocker() -> None:
    """Aligned invoice and transport evidence allow Method A with warning."""

    result = await BatchValuator(_orchestrator()).valuate_item(
        _hostalen_item(),
        job=_job(document_bundle=_set1_bundle()),
    )

    assert result.status is not ItemStatus.REQUIRES_INPUT
    assert result.customs_value == 25712.50
    assert result.valuation_method_used == "Method A - Transaction Value"
    assert not any("sale_for_export" in value for value in result.missing_information)
    assert result.declaration_valuation_worksheet is not None
    worksheet = result.declaration_valuation_worksheet
    assert worksheet.valuation_input.method_a_eligibility is not None
    assert worksheet.valuation_input.method_a_eligibility.sale_for_export_to_eu_confirmed is True
    assert worksheet.valuation_input.deductions.transport_internal_eu == Decimal("0")
    assert any("no separable post-border deduction" in note for note in worksheet.valuation_result.notes)
    assert any("custom_import_inv.pdf" in note for note in worksheet.valuation_result.notes)


@pytest.mark.asyncio
async def test_batch_valuation_keeps_sale_for_export_blocker_when_alignment_evidence_is_missing() -> None:
    """Missing buyer and destination evidence still blocks strict Method A."""

    duty_service = FixedDutyService()
    result = await BatchValuator(_orchestrator(duty_service=duty_service)).valuate_item(
        _hostalen_item(),
        job=_job(document_bundle=_set1_bundle(include_buyer=False, include_destination=False)),
    )

    assert result.status is ItemStatus.REQUIRES_INPUT
    assert result.customs_value == 25712.50
    assert result.duty_rate == 0.0
    assert duty_service.calls == [("3901209000", "DE")]
    assert any("sale_for_export" in value for value in result.missing_information)


@pytest.mark.asyncio
async def test_batch_valuation_related_party_still_blocks_when_price_support_is_missing() -> None:
    """Method A inference must not suppress related-party support blockers."""

    job = _job(
        document_bundle=_set1_bundle(),
        supporting_context=SupportingDocContext(
            incoterm_mentioned="DAP",
            incoterm_named_place="Sofia",
            shipping_route="Turkey to Sofia, Bulgaria",
            direct_transport_hint=True,
            buyer_seller_related=True,
        ),
    )

    result = await BatchValuator(_orchestrator()).valuate_item(_hostalen_item(), job=job)

    assert result.status is ItemStatus.REQUIRES_INPUT
    assert result.customs_value is None
    assert any("related_party_justification" in value for value in result.missing_information)


@pytest.mark.asyncio
async def test_declaration_valuation_uses_atr_treatment_country_for_duty_lookup() -> None:
    """A.TR movement evidence should make duty lookup use dispatch country TR."""

    duty_service = FixedDutyService()
    worksheet = await value_declaration_lines(
        [
            NormalizedDeclarationLine(
                line_id="decl-line-001",
                source_line_id="invoice-line-001",
                description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
                value="25712.50",
                currency="EUR",
                origin_country="DE",
                hs_code="3901209000",
            )
        ],
        DeclarationValuationShipmentInput(
            shipment_id="set-1-hostalen",
            invoice_date=date(2026, 6, 22),
            currency="EUR",
            incoterm="DAP",
        ),
        orchestrator=_orchestrator(duty_service=duty_service),
        duty_treatment_country="TÜRKİYE",
    )

    assert duty_service.calls == [("3901209000", "TR")]
    assert worksheet.lines[0].valuation_result.duty_rate == Decimal("0.0")
    assert worksheet.lines[0].duty.status == "calculated"


@pytest.mark.asyncio
async def test_unverified_atr_candidate_does_not_override_origin_geography() -> None:
    """A treatment label without dispatch/proof evidence cannot change lookup geography."""

    duty_service = FixedDutyService()
    item = _hostalen_item()
    item.duty_treatment_result = DutyTreatmentResult(
        line_id="decl-line-001",
        route="customs_union",
        status="requires_review",
        treatment_name="EU-Turkiye customs union (A.TR) candidate",
        evidence=["dispatch_country=TR", "proof=A.TR"],
        movement_free_circulation_document="A.TR",
        review_required=True,
    )

    result = await BatchValuator(
        _orchestrator(duty_service=duty_service)
    ).valuate_item(
        item,
        job=_job(document_bundle=_set1_bundle()),
    )

    assert duty_service.calls == [("3901209000", "DE")]
    assert result.duty_rate == 0.0


@pytest.mark.asyncio
async def test_batch_item_revaluation_surfaces_unlinked_freight_for_reviewer_confirmation() -> None:
    """A single extracted freight charge must remain reviewable on the item."""

    job = _job(document_bundle=_set1_bundle())
    shipment = DeclarationValuationShipmentInput(
        shipment_id=job.job_id,
        invoice_date=job.invoice_date,
        currency="EUR",
        incoterm="FCA",
        charge_decisions=[
            DeclarationValuationChargeDecision(
                charge_id="freight-to-border",
                section_key="freight",
                label="Freight to the EU border",
                amount=Decimal("1250.00"),
                currency="EUR",
                source_document="freight-forwarding-invoice.pdf",
                source_field="valuation.freight_amount",
                decision="review_required",
                reason="Allocate the extracted freight before customs-value treatment.",
                legal_category="UCC Article 71(1)(e)(i)",
                review_required=True,
                service_type="freight",
                route_segment="unallocated_pre_post_entry",
                included_in_invoice="not_included",
                included_in_price="not_included",
                customs_value_decision="review_required",
                customs_value_review_required=True,
                association_status="review_required",
            )
        ],
    )
    job.declaration_valuation_worksheet = DeclarationValuationWorksheet(
        shipment_id=job.job_id,
        shipment=shipment,
    )

    result = await BatchValuator(_orchestrator()).valuate_item(
        _hostalen_item(),
        job=job,
    )

    assert result.valuation_cascade_review is not None
    freight = next(
        adjustment
        for adjustment in result.valuation_cascade_review.additions
        if adjustment.key == "transport_to_border"
    )
    assert freight.amount == Decimal("1250.00")
    assert freight.currency == "EUR"
    assert freight.status == "needs_review"
    assert freight.source_state == "document_extracted"
    assert result.customs_value == 25712.50
    assert result.declaration_valuation_worksheet is not None
    assert result.declaration_valuation_worksheet.additions == result.valuation_cascade_review.additions


def _orchestrator(duty_service: FixedDutyService | None = None) -> ValuationOrchestrator:
    return ValuationOrchestrator(
        calculator=ValuationCalculator(currency_service=FixedCurrencyService()),
        historical_repo=EmptyHistoricalRepository(),
        duty_service=duty_service or FixedDutyService(),
        llm_provider=object(),
    )


def _hostalen_item() -> ProcessedLineItem:
    return ProcessedLineItem(
        line_number=1,
        description="PE - HDPE PIPE - HOSTALEN CRP100 BLACK",
        invoice_value=25712.50,
        currency="EUR",
        taric_code="3901209000",
        origin_country="DE",
        quantity=23.375,
        unit="MT",
        incoterm="DAP",
    )


def _job(
    *,
    document_bundle: DocumentBundle,
    supporting_context: SupportingDocContext | None = None,
) -> BatchJob:
    return BatchJob(
        job_id="set-1-hostalen-valuation",
        trade_direction="import",
        invoice_date=date(2026, 5, 20),
        supporting_context=supporting_context
        or SupportingDocContext(
            incoterm_mentioned="DAP",
            incoterm_named_place="Sofia",
            shipping_route="Turkey to Sofia, Bulgaria",
            direct_transport_hint=True,
            direct_transport_evidence=["Bill of lading and CMR link the shipment to Sofia."],
        ),
        document_bundle=document_bundle,
    )


def _set1_bundle(
    *,
    include_buyer: bool = True,
    include_destination: bool = True,
) -> DocumentBundle:
    return DocumentBundle(
        bundle_id="set-1-hostalen",
        primary_goods_document="commercial_invoice.pdf",
        documents=[
            DocumentRecord(
                filename="commercial_invoice.pdf",
                document_type=DocumentType.COMMERCIAL_INVOICE,
                role=DocumentRole.PRIMARY_GOODS_INVOICE,
                confidence=0.95,
                title="Commercial invoice",
            ),
            DocumentRecord(
                filename="Bill_of_Landing.pdf",
                document_type=DocumentType.BILL_OF_LADING,
                role=DocumentRole.SUPPORTING_TRANSPORT,
                confidence=0.9,
                title="Bill of lading",
            ),
            DocumentRecord(
                filename="custom_import_inv.pdf",
                document_type=DocumentType.SERVICE_INVOICE,
                role=DocumentRole.IGNORE,
                confidence=0.9,
                title="Customs brokerage/service invoice",
            ),
        ],
        document_links=[
            DocumentLink(
                source_filename="Bill_of_Landing.pdf",
                target_filename="commercial_invoice.pdf",
                relation="same shipment reference and destination",
                confidence=0.9,
                usable_for=[DocumentEvidenceUse.TRANSPORT, DocumentEvidenceUse.VALUATION],
            )
        ],
        declaration_facts=_facts(
            include_buyer=include_buyer,
            include_destination=include_destination,
        ),
    )


def _facts(*, include_buyer: bool, include_destination: bool) -> DeclarationFactBundle:
    return DeclarationFactBundle(
        parties=PartyDeclarationFacts(
            seller=_fact("party.seller", DeclarationFactCategory.PARTY, "Seller GmbH"),
            buyer=_fact("party.buyer", DeclarationFactCategory.PARTY, "Buyer Sofia Ltd")
            if include_buyer
            else None,
            consignee=_fact("party.consignee", DeclarationFactCategory.PARTY, "Buyer Sofia Ltd")
            if include_buyer
            else None,
        ),
        invoice=InvoiceDeclarationFacts(
            invoice_number=_fact("invoice.invoice_number", DeclarationFactCategory.INVOICE, "INV-SET1"),
            invoice_date=_fact("invoice.invoice_date", DeclarationFactCategory.INVOICE, "2026-05-20"),
            goods_value=_fact("invoice.goods_value", DeclarationFactCategory.INVOICE, "25712.50 EUR"),
        ),
        incoterms=IncotermDeclarationFacts(
            incoterm=_fact("incoterm.incoterm", DeclarationFactCategory.INCOTERM, "DAP Sofia")
        ),
        countries=CountryDeclarationFacts(
            destination_country=_fact("country.destination_country", DeclarationFactCategory.COUNTRY, "BG")
            if include_destination
            else None
        ),
        transport=TransportDeclarationFacts(
            route_to=_fact("transport.route_to", DeclarationFactCategory.TRANSPORT, "Sofia, Bulgaria")
            if include_destination
            else None
        ),
    )


def _fact(key: str, category: DeclarationFactCategory, value: str) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.9,
        material=True,
        anchors=[
            DeclarationSourceAnchor(
                source_document="commercial_invoice.pdf",
                source_type="commercial_invoice",
                field_path=key,
                excerpt=value,
                page_number=1,
                confidence=0.9,
            )
        ],
    )
