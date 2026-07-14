"""Acceptance tests for AUDIT-BATCH-018 route-leg valuation treatment."""

from __future__ import annotations

from decimal import Decimal

import pytest

from customs_assistant.batch.declaration_valuation import (
    declaration_valuation_shipment_input_from_bundle,
    ordered_transport_route_legs,
    route_leg_consistency_issues,
    transport_route_legs_from_bundle,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentRole,
    DocumentType,
    SupportingDocumentEvidenceItem,
    SupportingDocumentEvidenceStore,
    SupportingEvidenceBucket,
    SupportingFactReliability,
    ValuationEvidence,
)
from customs_assistant.core.models import (
    ConfidenceLevel,
    EvidenceFact,
    EvidenceProvenance,
    ShipmentRouteLeg,
    ValuationResult,
)
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationValuationLineInput,
    DeclarationValuationWorksheetInput,
    build_declaration_valuation_worksheet,
)


class _FixedValuationProvider:
    """Deterministic provider returning the prepared Article 70 inputs."""

    async def calculate(self, input_data, item_info) -> ValuationResult:
        """Add prepared border freight and insurance without external calls."""

        _ = item_info
        customs_value = input_data.base_price
        customs_value += input_data.freight_to_eu_border or Decimal("0")
        customs_value += input_data.insurance_cost or Decimal("0")
        return ValuationResult(
            transaction_value=input_data.base_price,
            currency="EUR",
            customs_value=customs_value,
            valuation_method="Method A - Transaction Value",
            confidence=ConfidenceLevel.HIGH,
            finality="final",
            duty_rate=Decimal("0"),
            duty_amount=Decimal("0"),
            total_landed_cost=customs_value,
            exchange_rate_used=Decimal("1"),
        )


def test_sea_transit_and_road_are_ordered_legs_not_mode_conflicts() -> None:
    """Physical modes and customs transit coexist as connected ordered legs."""

    legs = [
        ShipmentRouteLeg(
            leg_id="leg-road",
            sequence=3,
            mode="road",
            origin="Sofia",
            destination="Plovdiv",
            customs_scope="post_first_destination",
        ),
        ShipmentRouteLeg(
            leg_id="leg-sea",
            sequence=1,
            mode="sea",
            origin="Mersin",
            destination="Varna",
            customs_scope="eu_border",
        ),
        ShipmentRouteLeg(
            leg_id="leg-transit",
            sequence=2,
            mode="customs_transit",
            origin="Varna",
            destination="Sofia",
            customs_scope="transit",
            transit_procedure=True,
        ),
    ]

    ordered = ordered_transport_route_legs(legs)
    assert [leg.leg_id for leg in ordered] == ["leg-sea", "leg-transit", "leg-road"]
    assert [leg.mode for leg in ordered] == ["sea", "customs_transit", "road"]
    assert route_leg_consistency_issues(ordered) == []


def test_routed_document_facts_derive_connected_multimodal_legs() -> None:
    """The production bundle adapter derives one leg per transport document."""

    bundle = _bundle(incoterm="EXW", named_place="Mersin")
    bundle.declaration_facts.transport.mode = _transport_fact(
        "transport.mode",
        "Sea",
        "bill-of-lading.pdf",
    )
    bundle.declaration_facts.transport.route_from = _transport_fact(
        "transport.route_from",
        "Mersin",
        "bill-of-lading.pdf",
    )
    bundle.declaration_facts.transport.route_to = _transport_fact(
        "transport.route_to",
        "Varna",
        "bill-of-lading.pdf",
    )
    bundle.declaration_facts.alternatives.extend(
        [
            _transport_fact("transport.mode", "NCTS transit", "transit.pdf"),
            _transport_fact("transport.route_from", "Varna", "transit.pdf"),
            _transport_fact("transport.route_to", "Sofia", "transit.pdf"),
            _transport_fact("transport.mode", "Road / CMR", "cmr.pdf"),
            _transport_fact("transport.route_from", "Sofia", "cmr.pdf"),
            _transport_fact("transport.route_to", "Plovdiv", "cmr.pdf"),
        ]
    )

    legs = transport_route_legs_from_bundle(bundle)
    assert [leg.mode for leg in legs] == ["sea", "customs_transit", "road"]
    assert [(leg.origin, leg.destination) for leg in legs] == [
        ("Mersin", "Varna"),
        ("Varna", "Sofia"),
        ("Sofia", "Plovdiv"),
    ]
    assert route_leg_consistency_issues(legs) == []


def test_charge_ledger_records_leg_service_scope_price_inclusion_and_dual_bases() -> None:
    """Every routed charge exposes all route and valuation treatment dimensions."""

    route_leg = ShipmentRouteLeg(
        leg_id="leg-border-road",
        sequence=1,
        mode="road",
        origin="Istanbul",
        destination="EU border",
        customs_scope="eu_border",
        evidence=[_provenance("cmr.pdf", "transport.route_leg", "leg-border-road Istanbul EU border")],
    )
    bundle = _bundle(incoterm="EXW", named_place="Istanbul")
    bundle.declaration_facts.transport.route_legs = [route_leg]
    bundle.valuation_evidence.freight_amounts = [
        _evidence_fact(
            "valuation.freight_amount",
            "280.00 EUR",
            source_document="freight.pdf",
            excerpt="leg-border-road freight 280.00 EUR",
        )
    ]

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="audit-batch-018-ledger",
    )
    freight = next(charge for charge in shipment.charge_decisions if charge.service_type == "freight")
    invoice = next(charge for charge in shipment.charge_decisions if charge.service_type == "goods_value")

    assert shipment.route_legs == [route_leg]
    assert shipment.freight_to_eu_border == Decimal("280.00")
    assert freight.route_leg_id == "leg-border-road"
    assert freight.route_segment == "to_eu_border"
    assert freight.border_scope == "eu_border"
    assert freight.first_destination_scope == "not_applicable"
    assert freight.included_in_price == "not_included"
    assert freight.customs_value_decision == "include"
    assert freight.import_vat_decision == "already_included"
    assert invoice.border_scope == "not_applicable"
    assert invoice.first_destination_scope == "not_applicable"
    assert invoice.included_in_price == "included"


@pytest.mark.asyncio
async def test_set9_exw_value_and_freight_reconcile_to_bgn_benchmark() -> None:
    """EUR 315 plus EUR 280 converts to the BGN 1,163.72 benchmark."""

    bundle = _bundle(incoterm="EXW", named_place="Istanbul", goods_value="315.00 EUR")
    bundle.valuation_evidence.freight_amounts = [
        _evidence_fact("valuation.freight_amount", "280.00 EUR", source_document="freight.pdf")
    ]
    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="SET-9-route-benchmark",
        declaration_currency="BGN",
    )
    worksheet = await build_declaration_valuation_worksheet(
        DeclarationValuationWorksheetInput(
            shipment=shipment,
            lines=[
                DeclarationValuationLineInput(
                    line_id="set9-line-001",
                    description="Expanded perlite",
                    invoice_value=Decimal("315.00"),
                    currency="EUR",
                )
            ],
        ),
        orchestrator=_FixedValuationProvider(),
    )

    assert worksheet.total_customs_value_eur == Decimal("595.00")
    assert worksheet.declaration_exchange_rate == Decimal("1.95583")
    assert worksheet.total_customs_value_declaration_currency == Decimal("1163.72")


def test_set10_not_insured_resolves_zero_instead_of_missing() -> None:
    """Explicit negative insurance evidence creates a reviewed zero decision."""

    bundle = _bundle(incoterm="EXW", named_place="Istanbul")
    bundle.valuation_evidence.insurance_amounts = [
        _evidence_fact(
            "valuation.insurance_status",
            "Not insured",
            source_document="commercial_invoice.pdf",
            excerpt="Insurance status: not insured",
        )
    ]

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="SET-10-not-insured",
    )
    insurance = next(charge for charge in shipment.charge_decisions if charge.service_type == "insurance")

    assert shipment.insurance_status == "confirmed_zero"
    assert shipment.insurance_cost == Decimal("0")
    assert insurance.amount == Decimal("0")
    assert insurance.customs_value_decision == "exclude"
    assert insurance.import_vat_decision == "exclude"
    assert insurance.review_required is False


def test_set11_cip_does_not_double_add_included_carriage_or_insurance() -> None:
    """CIP evidence stays visible while included costs are not added again."""

    bundle = _bundle(incoterm="CIP", named_place="Sofia")
    bundle.valuation_evidence = ValuationEvidence(
        freight_amounts=[
            _evidence_fact("valuation.freight_amount", "400.00 EUR", source_document="freight.pdf")
        ],
        insurance_amounts=[
            _evidence_fact(
                "valuation.insurance_amount",
                "25.00 EUR",
                source_document="insurance.pdf",
                excerpt="Insurance premium 25.00 EUR",
            )
        ],
    )

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="SET-11-cip",
    )
    included = [
        charge
        for charge in shipment.charge_decisions
        if charge.service_type in {"freight", "insurance"}
    ]

    assert shipment.freight_to_eu_border is None
    assert shipment.insurance_cost is None
    assert shipment.insurance_status == "included_in_price"
    assert len(included) == 2
    assert all(charge.included_in_price == "included" for charge in included)
    assert all(charge.customs_value_decision == "already_included" for charge in included)


def test_destination_and_post_arrival_charges_stay_separate_and_reviewable() -> None:
    """SET_6/SET_8-style destination charges are never blanket-added."""

    bundle = _bundle(incoterm="CIP", named_place="Varna")
    store = SupportingDocumentEvidenceStore()
    for index, (field_key, amount) in enumerate(
        (
            ("valuation.destination_charge", "80.00 EUR"),
            ("valuation.post_arrival_handling", "45.00 EUR"),
        ),
        start=1,
    ):
        store.add_item(
            SupportingDocumentEvidenceItem(
                bucket=SupportingEvidenceBucket.SERVICE_CHARGES,
                kind="declaration_fact",
                field_key=field_key,
                source_document=f"destination-{index}.pdf",
                source_document_type=DocumentType.SERVICE_INVOICE,
                source_role=DocumentRole.IGNORE,
                legal_function="service_charge",
                value=amount,
                excerpt=f"{field_key} {amount}",
                provenance=[_provenance(f"destination-{index}.pdf", field_key, amount)],
                usable_for=[DocumentEvidenceUse.VALUATION, DocumentEvidenceUse.REVIEW_ONLY],
                reliability=SupportingFactReliability.REVIEW_ONLY,
            )
        )
    bundle.supporting_evidence_store = store

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id="SET-6-SET-8-destination",
    )
    destination = [
        charge
        for charge in shipment.charge_decisions
        if charge.service_type == "post_import_transport"
    ]

    assert len(destination) == 2
    assert {charge.amount for charge in destination} == {Decimal("80.00"), Decimal("45.00")}
    assert all(charge.route_segment == "post_entry" for charge in destination)
    assert all(charge.border_scope == "post_entry" for charge in destination)
    assert all(charge.customs_value_decision == "exclude" for charge in destination)
    assert all(charge.import_vat_decision == "review_required" for charge in destination)
    assert all(charge.review_required for charge in destination)


def _bundle(
    *,
    incoterm: str,
    named_place: str,
    goods_value: str = "1500.00 EUR",
) -> DocumentBundle:
    facts = DeclarationFactBundle(
        invoice=type(DeclarationFactBundle().invoice)(
            invoice_date=_fact("invoice.invoice_date", "2026-07-02"),
            goods_value=_fact("invoice.goods_value", goods_value),
        ),
        currencies=type(DeclarationFactBundle().currencies)(
            transaction_currency=_fact("currency.transaction_currency", "EUR"),
            freight_currency=_fact("currency.freight_currency", "EUR"),
        ),
        incoterms=type(DeclarationFactBundle().incoterms)(
            incoterm=_fact("incoterm.code", incoterm),
            named_place=_fact("incoterm.named_place", named_place),
        ),
    )
    return DocumentBundle(bundle_id="audit-batch-018", declaration_facts=facts)


def _fact(key: str, value: str) -> DeclarationFact:
    category = (
        DeclarationFactCategory.INVOICE
        if key.startswith("invoice.")
        else DeclarationFactCategory.CURRENCY
        if key.startswith("currency.")
        else DeclarationFactCategory.INCOTERM
    )
    return DeclarationFact(
        key=key,
        category=category,
        value=value,
        confidence=0.95,
        anchors=[
            DeclarationSourceAnchor(
                source_document="commercial_invoice.pdf",
                source_type=DocumentType.COMMERCIAL_INVOICE.value,
                field_path=key,
                excerpt=f"{key}: {value}",
                page_number=1,
                confidence=0.95,
            )
        ],
    )


def _provenance(source_document: str, field_path: str, excerpt: str) -> EvidenceProvenance:
    return EvidenceProvenance(
        source_document=source_document,
        source_type="ocr",
        field_path=field_path,
        excerpt=excerpt,
        page_number=1,
        confidence=0.9,
    )


def _transport_fact(key: str, value: str, source_document: str) -> DeclarationFact:
    return DeclarationFact(
        key=key,
        category=DeclarationFactCategory.TRANSPORT,
        value=value,
        confidence=0.9,
        anchors=[
            DeclarationSourceAnchor(
                source_document=source_document,
                source_type="ocr",
                field_path=key,
                excerpt=f"{key}: {value}",
                page_number=1,
            )
        ],
    )


def _evidence_fact(
    key: str,
    value: str,
    *,
    source_document: str,
    excerpt: str | None = None,
) -> EvidenceFact:
    return EvidenceFact(
        key=key,
        value=value,
        label=key,
        confidence=0.9,
        provenance=[_provenance(source_document, key, excerpt or f"{key}: {value}")],
        material=True,
        requires_confirmation=False,
    )
