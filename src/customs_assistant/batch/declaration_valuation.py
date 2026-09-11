"""Batch adapters for declaration valuation worksheets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from itertools import pairwise
from typing import TYPE_CHECKING, Literal

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationGoodsLine,
    DocumentBundle,
    DocumentRole,
    DocumentType,
    InsuranceInclusionDecision,
    InsuranceMonetaryFact,
    SupportingDocumentEvidenceItem,
    SupportingEvidenceBucket,
)
from customs_assistant.batch.trade_dates import parse_trade_document_date
from customs_assistant.core.models import EvidenceProvenance, ShipmentRouteLeg
from customs_assistant.core.money import normalize_monetary_currency, parse_money_amount
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationMethodAEvidenceProfile,
    DeclarationValuationAdjustment,
    DeclarationValuationChargeDecision,
    DeclarationValuationLineInput,
    DeclarationValuationProvider,
    DeclarationValuationReviewerOverride,
    DeclarationValuationShipmentInput,
    DeclarationValuationWorksheet,
    DeclarationValuationWorksheetInput,
    ValuationChargeDecision,
    build_declaration_valuation_worksheet,
)
from customs_assistant.valuation.freight_policy import apply_unsplit_freight_policy

if TYPE_CHECKING:
    from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
    from customs_assistant.batch.document_intelligence.entity_graph import EntityGraphLink
    from customs_assistant.batch.document_intelligence.models import DocumentRecord
    from customs_assistant.core.models import EvidenceFact


def declaration_valuation_shipment_input_from_bundle(
    bundle: DocumentBundle,
    *,
    fallback_shipment_id: str,
    declaration_currency: str | None = None,
    customs_date: date | None = None,
) -> DeclarationValuationShipmentInput:
    """Build shipment-level valuation input from declaration document facts.

    Args:
        bundle: Validated document bundle with declaration facts.
        fallback_shipment_id: Shipment identifier to use when the bundle has no ID.
        declaration_currency: Optional target declaration currency, e.g. BGN.
        customs_date: Explicit legal date for historical customs exchange rates.

    Returns:
        Shipment-level valuation input for declaration worksheet building.

    Raises:
        ValueError: If the bundle does not contain a parseable invoice date.
    """

    facts = bundle.declaration_facts
    invoice_date = _invoice_date_from_fact(facts.invoice.invoice_date)
    if invoice_date is None:
        raise ValueError("bundle declaration facts require a parseable invoice date")

    incoterm_text = _fact_text(facts.incoterms.incoterm)
    incoterm = _incoterm_code(incoterm_text)
    incoterm_named_place = _fact_text(facts.incoterms.named_place) or _incoterm_named_place_from_text(incoterm_text)
    currency = _goods_transaction_currency(bundle)
    notes = _valuation_notes_from_bundle(bundle)
    route_legs = transport_route_legs_from_bundle(bundle)
    notes.extend(f"route_leg_review_required={issue}" for issue in route_leg_consistency_issues(route_legs))
    freight = _freight_mapping_from_bundle(
        bundle,
        currency=currency,
        incoterm=incoterm,
        incoterm_named_place=incoterm_named_place,
    )
    notes.extend(freight.notes)
    insurance = _insurance_mapping_from_bundle(
        bundle,
        currency=currency,
        incoterm=incoterm,
        incoterm_named_place=incoterm_named_place,
    )
    notes.extend(insurance.notes)
    adjustments = _credit_note_adjustments_from_bundle(bundle, currency=currency)
    for adjustment in adjustments:
        notes.append(
            f"credit_note_applied={_format_decimal(adjustment.amount)} {adjustment.currency}"
            if adjustment.reviewer_status == "applied"
            else f"credit_note_review_required={_format_decimal(adjustment.amount)} {adjustment.currency}"
        )
    charge_decisions = _valuation_charge_decisions_from_bundle(
        bundle,
        currency=currency,
        incoterm=incoterm,
        incoterm_named_place=incoterm_named_place,
        adjustments=adjustments,
    )
    return DeclarationValuationShipmentInput(
        shipment_id=bundle.bundle_id or fallback_shipment_id,
        invoice_date=invoice_date,
        customs_date=customs_date,
        currency=currency,
        incoterm=incoterm,
        incoterm_named_place=incoterm_named_place,
        freight_to_eu_border=freight.freight_to_eu_border,
        freight_internal_eu=freight.freight_internal_eu,
        freight_split_detected=freight.freight_split_detected,
        insurance_cost=insurance.insurance_cost,
        valuation_adjustments=adjustments,
        charge_decisions=charge_decisions,
        route_legs=route_legs,
        insurance_status=insurance.status,
        declaration_currency=(declaration_currency or "EUR").upper(),
        notes=list(dict.fromkeys(notes)),
    )


def declaration_valuation_input_from_lines(
    lines: list[NormalizedDeclarationLine],
    shipment: DeclarationValuationShipmentInput,
    *,
    reviewer_overrides: list[DeclarationValuationReviewerOverride] | None = None,
    duty_treatment_country: str | None = None,
) -> DeclarationValuationWorksheetInput:
    """Build a valuation worksheet input from normalized declaration lines.

    Args:
        lines: Normalized declaration lines from declaration fact extraction.
        shipment: Shipment-level valuation facts.
        reviewer_overrides: Optional reviewer overrides to apply during valuation.
        duty_treatment_country: Optional duty treatment country/area applied
            to each line when supported by shipment-level evidence.

    Returns:
        Declaration valuation worksheet input.
    """

    return DeclarationValuationWorksheetInput(
        shipment=shipment,
        lines=[
            _line_input_from_normalized(
                line,
                duty_treatment_country=duty_treatment_country,
            )
            for line in lines
        ],
        reviewer_overrides=reviewer_overrides or [],
    )


def declaration_valuation_input_from_bundle(
    lines: list[NormalizedDeclarationLine],
    bundle: DocumentBundle,
    *,
    fallback_shipment_id: str,
    reviewer_overrides: list[DeclarationValuationReviewerOverride] | None = None,
    duty_treatment_country: str | None = None,
    declaration_currency: str | None = None,
    method_a_evidence: DeclarationMethodAEvidenceProfile | None = None,
    customs_date: date | None = None,
) -> DeclarationValuationWorksheetInput:
    """Build valuation worksheet input from normalized lines and bundle evidence.

    Args:
        lines: Normalized declaration lines.
        bundle: Validated document bundle with valuation evidence.
        fallback_shipment_id: Shipment identifier to use when the bundle has no ID.
        reviewer_overrides: Optional reviewer overrides.
        duty_treatment_country: Optional duty-treatment country/area.
        declaration_currency: Optional target declaration currency, e.g. BGN.
        method_a_evidence: Optional document-alignment evidence for Method A.
        customs_date: Explicit legal date for historical customs exchange rates.

    Returns:
        Declaration valuation worksheet input with bundle-level freight,
        insurance, credit-note, and declaration-currency evidence applied.
    """

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id=fallback_shipment_id,
        declaration_currency=declaration_currency,
        customs_date=customs_date,
    )
    if method_a_evidence is not None:
        shipment = shipment.model_copy(
            update={"method_a_evidence": method_a_evidence},
            deep=True,
        )
    worksheet_input = declaration_valuation_input_from_lines(
        lines,
        shipment,
        reviewer_overrides=reviewer_overrides,
        duty_treatment_country=duty_treatment_country,
    )
    adjusted_lines = _apply_valuation_adjustments_to_lines(
        worksheet_input.lines,
        shipment.valuation_adjustments,
    )
    return worksheet_input.model_copy(update={"lines": adjusted_lines}, deep=True)


async def value_declaration_lines(
    lines: list[NormalizedDeclarationLine],
    shipment: DeclarationValuationShipmentInput,
    *,
    reviewer_overrides: list[DeclarationValuationReviewerOverride] | None = None,
    orchestrator: DeclarationValuationProvider | None = None,
    duty_treatment_country: str | None = None,
) -> DeclarationValuationWorksheet:
    """Value normalized declaration lines and return a shipment worksheet.

    Args:
        lines: Normalized declaration lines from declaration fact extraction.
        shipment: Shipment-level valuation facts.
        reviewer_overrides: Optional reviewer overrides.
        orchestrator: Optional valuation provider for tests or custom wiring.
        duty_treatment_country: Optional duty treatment country/area applied
            to each line when supported by shipment-level evidence.

    Returns:
        Shipment valuation worksheet with line-level cascade and duty details.
    """

    worksheet_input = declaration_valuation_input_from_lines(
        lines,
        shipment,
        reviewer_overrides=reviewer_overrides,
        duty_treatment_country=duty_treatment_country,
    )
    return await build_declaration_valuation_worksheet(
        worksheet_input,
        orchestrator=orchestrator,
    )


async def value_declaration_lines_from_bundle(
    lines: list[NormalizedDeclarationLine],
    bundle: DocumentBundle,
    *,
    fallback_shipment_id: str,
    reviewer_overrides: list[DeclarationValuationReviewerOverride] | None = None,
    orchestrator: DeclarationValuationProvider | None = None,
    duty_treatment_country: str | None = None,
    declaration_currency: str | None = None,
    method_a_evidence: DeclarationMethodAEvidenceProfile | None = None,
    customs_date: date | None = None,
) -> DeclarationValuationWorksheet:
    """Value declaration lines using bundle-level valuation evidence.

    Args:
        lines: Normalized declaration lines from declaration fact extraction.
        bundle: Document bundle containing freight, insurance, and credit-note
            evidence.
        fallback_shipment_id: Shipment ID used when the bundle has no ID.
        reviewer_overrides: Optional reviewer overrides.
        orchestrator: Optional valuation provider for tests or custom wiring.
        duty_treatment_country: Optional duty-treatment country/area.
        declaration_currency: Optional target declaration currency, e.g. BGN.
        method_a_evidence: Optional document-alignment evidence for Method A.
        customs_date: Explicit legal date for historical customs exchange rates.

    Returns:
        Shipment valuation worksheet with bundle evidence applied.
    """

    worksheet_input = declaration_valuation_input_from_bundle(
        lines,
        bundle,
        fallback_shipment_id=fallback_shipment_id,
        reviewer_overrides=reviewer_overrides,
        duty_treatment_country=duty_treatment_country,
        declaration_currency=declaration_currency,
        method_a_evidence=method_a_evidence,
        customs_date=customs_date,
    )
    return await build_declaration_valuation_worksheet(
        worksheet_input,
        orchestrator=orchestrator,
    )


@dataclass(frozen=True)
class _FreightMapping:
    freight_to_eu_border: Decimal | None = None
    freight_internal_eu: Decimal | None = None
    freight_split_detected: bool = False
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class _InsuranceMapping:
    insurance_cost: Decimal | None = None
    status: Literal[
        "confirmed_zero",
        "premium_observed",
        "included_in_price",
        "excluded",
        "missing",
        "needs_review",
    ] = "missing"
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class _MoneyCandidate:
    amount: Decimal
    currency: str
    source_document: str = ""
    field_path: str = ""
    excerpt: str = ""
    source_type: str = ""
    requires_confirmation: bool = False
    evidence_refs: tuple[EvidenceProvenance, ...] = ()
    explicit_zero: bool = False


@dataclass(frozen=True)
class _ChargeRouteContext:
    route_leg_id: str = ""
    route_segment: str = "unknown"
    border_scope: str = "unknown"
    first_destination_scope: str = "unknown"


@dataclass(frozen=True)
class _ChargeAssociation:
    transaction_id: str
    status: str
    reason: str


_EXPLICIT_ZERO_INSURANCE_RE = re.compile(
    r"\b(?:not\s+insured|no\s+insurance(?:\s+(?:coverage|arranged))?|without\s+insurance)\b|"
    r"\binsurance(?:\s+(?:cost|premium|amount|status))?\s*[:=\-]?\s*(?:none|nil|zero|0(?:[.,]0+)?)\b",
    re.IGNORECASE,
)


def ordered_transport_route_legs(legs: list[ShipmentRouteLeg]) -> list[ShipmentRouteLeg]:
    """Return deterministic route order without treating different modes as conflicts."""

    return sorted(
        (leg.model_copy(deep=True) for leg in legs),
        key=lambda leg: (leg.sequence, leg.leg_id),
    )


def route_leg_consistency_issues(legs: list[ShipmentRouteLeg]) -> list[str]:
    """Return structural route issues; distinct consecutive modes are valid."""

    ordered = ordered_transport_route_legs(legs)
    issues: list[str] = []
    leg_ids = [leg.leg_id for leg in ordered]
    sequences = [leg.sequence for leg in ordered]
    if len(leg_ids) != len(set(leg_ids)):
        issues.append("duplicate_route_leg_id")
    if len(sequences) != len(set(sequences)):
        issues.append("duplicate_route_leg_sequence")
    if sequences and sequences != list(range(1, len(sequences) + 1)):
        issues.append("non_contiguous_route_leg_sequence")
    for previous, current in pairwise(ordered):
        if (
            previous.destination
            and current.origin
            and previous.destination.casefold().strip() != current.origin.casefold().strip()
        ):
            issues.append(f"route_gap:{previous.leg_id}:{current.leg_id}")
    return issues


def transport_route_legs_from_bundle(bundle: DocumentBundle) -> list[ShipmentRouteLeg]:
    """Return explicit legs or derive document-scoped legs from routed facts."""

    explicit = ordered_transport_route_legs(bundle.declaration_facts.transport.route_legs)
    if explicit:
        if not _bundle_has_route_authority_context(bundle):
            return explicit
        approved_explicit: list[ShipmentRouteLeg] = []
        for leg in explicit:
            if not leg.evidence:
                approved_explicit.append(leg)
                continue
            source_identities = {_provenance_source_identity_for_bundle(bundle, evidence) for evidence in leg.evidence}
            if "" in source_identities or not source_identities:
                continue
            if all(_route_source_is_approved(bundle, source_identity) for source_identity in source_identities):
                approved_explicit.append(leg)
        return ordered_transport_route_legs(approved_explicit)

    transport = bundle.declaration_facts.transport
    facts = [
        fact
        for fact in (
            transport.mode,
            transport.route_from,
            transport.route_to,
            *bundle.declaration_facts.alternatives,
        )
        if fact is not None and fact.key in {"transport.mode", "transport.route_from", "transport.route_to"}
    ]
    by_document: dict[str, dict[str, DeclarationFact]] = {}
    for fact in facts:
        source_identity = _fact_source_identity_for_bundle(bundle, fact)
        if not source_identity:
            continue
        if not _route_source_is_approved(bundle, source_identity):
            continue
        by_document.setdefault(source_identity, {}).setdefault(fact.key, fact)

    derived: list[ShipmentRouteLeg] = []
    for source_identity, document_facts in sorted(by_document.items()):
        mode_text = _fact_text(document_facts.get("transport.mode")) or ""
        origin = _fact_text(document_facts.get("transport.route_from")) or ""
        destination = _fact_text(document_facts.get("transport.route_to")) or ""
        identity = "\x1f".join((source_identity, mode_text, origin, destination))
        evidence = [anchor.to_provenance() for fact in document_facts.values() for anchor in fact.anchors]
        derived.append(
            ShipmentRouteLeg(
                leg_id=f"route-leg-{sha256(identity.encode('utf-8')).hexdigest()[:12]}",
                sequence=1,
                mode=_transport_mode(mode_text),
                origin=origin,
                destination=destination,
                customs_scope=_derived_leg_scope(origin, destination, mode_text),
                transit_procedure=_transport_mode(mode_text) == "customs_transit",
                evidence=evidence,
            )
        )
    return _order_connected_route_legs(derived)


def _fact_source_identity_for_bundle(
    bundle: DocumentBundle,
    fact: DeclarationFact,
) -> str:
    """Resolve one fact source without trusting an ambiguous display name."""

    stable_identities = {
        identifier
        for anchor in fact.anchors
        for identifier in (
            anchor.source_document_id,
            anchor.source_segment_id,
        )
        if identifier
    }
    if stable_identities:
        if not bundle.documents:
            return next(iter(stable_identities)) if len(stable_identities) == 1 else ""
        resolved_records: list[DocumentRecord] = []
        for stable_identity in stable_identities:
            matches = [
                record for record in bundle.documents if stable_identity in {record.document_id, record.segment_id}
            ]
            if len(matches) != 1:
                return ""
            if all(record is not matches[0] for record in resolved_records):
                resolved_records.append(matches[0])
        if len(resolved_records) != 1:
            return ""
        return resolved_records[0].document_id or resolved_records[0].segment_id
    display_names = {anchor.source_document for anchor in fact.anchors if anchor.source_document}
    if len(display_names) != 1:
        return ""
    source_document = next(iter(display_names))
    if not bundle.documents:
        return source_document
    matches = [
        record
        for record in bundle.documents
        if record.filename == source_document and not (record.document_id or record.segment_id)
    ]
    if len(matches) != 1:
        # Legacy filename-only evidence is review-only when more than one
        # upload can own the name; do not derive an applicable route leg.
        return ""
    record = matches[0]
    return record.document_id or record.segment_id or source_document


def _provenance_source_identity_for_bundle(
    bundle: DocumentBundle,
    evidence: EvidenceProvenance,
) -> str:
    """Resolve explicit route evidence to exactly one packet document."""

    stable_ids = {
        identifier
        for identifier in (
            evidence.source_document_id,
            evidence.source_segment_id,
        )
        if identifier
    }
    if stable_ids:
        matches = [
            record
            for record in bundle.documents
            if stable_ids <= {identifier for identifier in (record.document_id, record.segment_id) if identifier}
        ]
        if len(matches) != 1:
            return ""
        record = matches[0]
        return record.document_id or record.segment_id
    if not evidence.source_document:
        return ""
    matches = [
        record
        for record in bundle.documents
        if record.filename == evidence.source_document and not (record.document_id or record.segment_id)
    ]
    if len(matches) != 1:
        return ""
    record = matches[0]
    return record.document_id or record.segment_id or evidence.source_document


def _route_source_is_approved(
    bundle: DocumentBundle,
    source_identity: str,
) -> bool:
    """Require approved graph scope before promoting a packet route fact."""

    if not _bundle_has_route_authority_context(bundle):
        return True
    graph = bundle._resolved_entity_graph()
    source_records = [
        record for record in bundle.documents if source_identity in {record.document_id, record.segment_id}
    ]
    if len(source_records) != 1:
        return False
    source_record = source_records[0]
    source_document_ids = {
        identifier for identifier in (source_record.document_id, source_record.segment_id) if identifier
    }
    source_entity_ids = {
        *source_document_ids,
        *(entity.entity_id for entity in graph.entities if entity.source_document_id in source_document_ids),
    }
    primary_document_ids = {
        identifier
        for identifier in (
            bundle.primary_goods_document_id,
            *(
                record.document_id or record.segment_id
                for record in bundle.documents
                if record.role.value == "primary_goods_invoice"
            ),
        )
        if identifier
    }
    if not primary_document_ids:
        return False
    primary_entity_ids = {
        *primary_document_ids,
        *(entity.entity_id for entity in graph.entities if entity.source_document_id in primary_document_ids),
    }
    approved_links = [
        link
        for link in graph.links
        if link.decision.value == "approved"
        and link.shipment_linkage == "primary_current_shipment"
        and bool({"transport", "valuation"} & set(link.usable_for))
    ]
    return _graph_entities_connected(
        source_entity_ids,
        primary_entity_ids,
        approved_links,
    )


def _bundle_has_route_authority_context(bundle: DocumentBundle) -> bool:
    """Return whether route facts require packet graph authorization."""

    graph = bundle._resolved_entity_graph()
    return bool(bundle.documents or graph.links or graph.migration_issues)


def _order_connected_route_legs(legs: list[ShipmentRouteLeg]) -> list[ShipmentRouteLeg]:
    """Order derived legs by endpoint continuity with stable fallback ordering."""

    remaining = sorted(
        legs,
        key=lambda leg: (leg.origin.casefold(), leg.destination.casefold(), leg.leg_id),
    )
    ordered: list[ShipmentRouteLeg] = []
    while remaining:
        if not ordered:
            destinations = {leg.destination.casefold().strip() for leg in remaining if leg.destination}
            start = next(
                (leg for leg in remaining if leg.origin and leg.origin.casefold().strip() not in destinations),
                remaining[0],
            )
        else:
            endpoint = ordered[-1].destination.casefold().strip()
            start = next(
                (leg for leg in remaining if endpoint and leg.origin.casefold().strip() == endpoint),
                remaining[0],
            )
        remaining.remove(start)
        ordered.append(start)
    return [leg.model_copy(update={"sequence": index}, deep=True) for index, leg in enumerate(ordered, 1)]


def _transport_mode(value: str) -> str:
    """Normalize a routed mode fact to the route-leg contract."""

    text = value.casefold()
    if any(token in text for token in ("transit", "ncts", "t1", "t2")):
        return "customs_transit"
    if any(token in text for token in ("sea", "ocean", "vessel", "maritime")):
        return "sea"
    if any(token in text for token in ("road", "truck", "lorry", "cmr")):
        return "road"
    if any(token in text for token in ("air", "flight", "awb")):
        return "air"
    if "rail" in text or "train" in text:
        return "rail"
    if "inland water" in text or "barge" in text:
        return "inland_waterway"
    if "multi" in text or "combined" in text:
        return "multimodal"
    return "unknown"


def _derived_leg_scope(origin: str, destination: str, mode: str) -> str:
    """Infer only conservative EU-entry scope from explicit endpoints."""

    if _transport_mode(mode) == "customs_transit":
        return "transit"
    origin_is_eu = _named_place_is_eu(origin)
    destination_is_eu = _named_place_is_eu(destination)
    if origin and destination and not origin_is_eu and destination_is_eu:
        return "eu_border"
    if origin_is_eu and destination_is_eu:
        return "post_entry_to_first_destination"
    if origin and destination and not origin_is_eu and not destination_is_eu:
        return "pre_entry"
    return "unknown"


def _charge_route_context(
    candidate: _MoneyCandidate,
    route_legs: list[ShipmentRouteLeg],
) -> _ChargeRouteContext:
    """Match a charge to one ordered route leg using explicit source text."""

    ordered = ordered_transport_route_legs(route_legs)
    if not ordered:
        return _ChargeRouteContext()
    text = " ".join(
        part
        for part in (
            candidate.source_document,
            candidate.field_path,
            candidate.excerpt,
        )
        if part
    ).casefold()
    matches = [
        leg
        for leg in ordered
        if leg.leg_id.casefold() in text
        or (leg.origin and leg.destination and leg.origin.casefold() in text and leg.destination.casefold() in text)
    ]
    if len(matches) != 1:
        if len(ordered) != 1:
            return _ChargeRouteContext()
        matches = ordered
    return _context_from_route_leg(matches[0])


def _context_from_route_leg(leg: ShipmentRouteLeg) -> _ChargeRouteContext:
    """Map a typed route-leg scope to charge-ledger scope fields."""

    mapping = {
        "pre_entry": ("pre_entry", "pre_entry", "not_applicable"),
        "eu_border": ("to_eu_border", "eu_border", "not_applicable"),
        "post_entry_to_first_destination": (
            "first_destination",
            "post_entry",
            "to_first_destination",
        ),
        "post_first_destination": (
            "post_entry",
            "post_entry",
            "beyond_first_destination",
        ),
        "transit": ("unknown", "unknown", "unknown"),
        "unknown": ("unknown", "unknown", "unknown"),
    }
    route_segment, border_scope, first_destination_scope = mapping[leg.customs_scope]
    return _ChargeRouteContext(
        route_leg_id=leg.leg_id,
        route_segment=route_segment,
        border_scope=border_scope,
        first_destination_scope=first_destination_scope,
    )


def _context_from_route_segment(route_segment: str) -> _ChargeRouteContext:
    """Return explicit dual-base scopes for a legacy route-segment label."""

    mapping = {
        "not_applicable": ("not_applicable", "not_applicable"),
        "to_eu_border": ("eu_border", "not_applicable"),
        "pre_entry": ("pre_entry", "not_applicable"),
        "post_entry": ("post_entry", "unknown"),
        "first_destination": ("post_entry", "to_first_destination"),
        "unallocated_pre_post_entry": ("unknown", "unknown"),
        "unknown": ("unknown", "unknown"),
    }
    border_scope, first_destination_scope = mapping.get(
        route_segment,
        ("unknown", "unknown"),
    )
    return _ChargeRouteContext(
        route_segment=route_segment,
        border_scope=border_scope,
        first_destination_scope=first_destination_scope,
    )


def _valuation_charge_decisions_from_bundle(
    bundle: DocumentBundle,
    *,
    currency: str,
    incoterm: str | None,
    incoterm_named_place: str | None,
    adjustments: list[DeclarationValuationAdjustment],
) -> list[DeclarationValuationChargeDecision]:
    """Build the source-backed valuation charge ledger for one packet."""

    decisions: list[DeclarationValuationChargeDecision] = []
    route_legs = transport_route_legs_from_bundle(bundle)
    invoice = _money_candidate_from_declaration_fact(
        bundle.declaration_facts.invoice.goods_value or bundle.declaration_facts.invoice.total_amount,
        fallback_currency=currency,
    )
    if invoice is not None:
        decisions.append(
            DeclarationValuationChargeDecision(
                charge_id="invoice-value",
                section_key="invoice_value",
                label="Commercial invoice goods value",
                amount=invoice.amount,
                currency=invoice.currency or currency,
                source_document=invoice.source_document or "source_not_recorded",
                source_field=invoice.field_path or "invoice.goods_value",
                decision="include",
                reason=_charge_evidence_reason(
                    ("Use the primary commercial invoice price as the Article 70 transaction-value starting point."),
                    invoice,
                ),
                legal_category="UCC Article 70(1)",
                review_required=(invoice.requires_confirmation or not bool(invoice.source_document)),
                service_type="goods_value",
                route_segment="not_applicable",
                included_in_invoice="included",
                included_in_price="included",
                border_scope="not_applicable",
                first_destination_scope="not_applicable",
                evidence_refs=list(invoice.evidence_refs),
                customs_value_decision="include",
                import_vat_decision="include",
                customs_value_reason=(
                    "Use the primary commercial invoice price as the Article 70 transaction-value starting point."
                ),
                import_vat_reason=("The reviewed transaction value enters the import-VAT base through customs value."),
                customs_value_review_required=(invoice.requires_confirmation or not bool(invoice.source_document)),
                import_vat_review_required=(invoice.requires_confirmation or not bool(invoice.source_document)),
            )
        )

    for adjustment in adjustments:
        decisions.append(
            DeclarationValuationChargeDecision(
                charge_id=adjustment.adjustment_id,
                section_key="deductions_credit_notes",
                label="Credit note" if adjustment.adjustment_type == "credit_note" else "Valuation adjustment",
                amount=adjustment.amount,
                currency=adjustment.currency or currency,
                source_document=adjustment.source_document or "source_not_recorded",
                source_field=f"valuation_adjustments.{adjustment.adjustment_type}",
                decision=("exclude" if adjustment.reviewer_status == "applied" else "review_required"),
                reason=adjustment.reason,
                legal_category="UCC Article 70(1) price actually paid or payable",
                review_required=adjustment.reviewer_status != "applied",
                service_type="price_adjustment",
                route_segment="not_applicable",
                included_in_invoice="not_included",
                included_in_price="not_included",
                border_scope="not_applicable",
                first_destination_scope="not_applicable",
                evidence_refs=list(adjustment.evidence_refs),
                customs_value_decision=("exclude" if adjustment.reviewer_status == "applied" else "review_required"),
                import_vat_decision=("exclude" if adjustment.reviewer_status == "applied" else "review_required"),
                customs_value_reason=adjustment.reason,
                import_vat_reason=(
                    "Apply a confirmed credit/debit relation consistently to the import-VAT transaction basis."
                ),
                customs_value_review_required=adjustment.reviewer_status != "applied",
                import_vat_review_required=adjustment.reviewer_status != "applied",
            )
        )

    freight_candidates = _money_candidates(
        [
            *bundle.valuation_evidence.freight_amounts,
            *bundle.transport_evidence.freight_amounts,
        ],
        fallback_currency=(_fact_text(bundle.declaration_facts.currencies.freight_currency) or currency),
    )
    first_linked_freight_index = next(
        (
            index
            for index, candidate in enumerate(freight_candidates)
            if _charge_association(
                bundle,
                candidate.source_document,
                evidence_refs=candidate.evidence_refs,
            ).status
            == "linked"
        ),
        None,
    )
    for index, freight in enumerate(freight_candidates):
        decisions.append(
            _freight_charge_decision(
                freight,
                currency=currency,
                incoterm=incoterm,
                incoterm_named_place=incoterm_named_place,
                multiple=len(freight_candidates) > 1,
                consumed=index == first_linked_freight_index,
                route_legs=route_legs,
            )
        )

    insurance_candidates = _money_candidates(
        bundle.valuation_evidence.insurance_amounts,
        fallback_currency=currency,
    )
    explicit_zero = _explicit_zero_insurance_candidate(bundle, fallback_currency=currency)
    if explicit_zero is not None and not any(candidate.amount > 0 for candidate in insurance_candidates):
        insurance_candidates = [explicit_zero]
    first_linked_insurance_index = next(
        (
            index
            for index, candidate in enumerate(insurance_candidates)
            if _charge_association(
                bundle,
                candidate.source_document,
                evidence_refs=candidate.evidence_refs,
            ).status
            == "linked"
        ),
        None,
    )
    for index, insurance in enumerate(insurance_candidates):
        typed_insurance = _typed_insurance_amount_for_candidate(bundle, insurance)
        decisions.append(
            _insurance_charge_decision(
                insurance,
                currency=currency,
                incoterm=incoterm,
                incoterm_named_place=incoterm_named_place,
                multiple=len(insurance_candidates) > 1,
                consumed=index == first_linked_insurance_index,
                route_legs=route_legs,
                inclusion_decision=(
                    typed_insurance.inclusion_decision
                    if typed_insurance is not None
                    else InsuranceInclusionDecision.PENDING
                ),
            )
        )

    supporting_items = bundle.supporting_evidence_store.all_items()
    supporting_currencies = _supporting_source_currencies(supporting_items)
    service_items_by_source: dict[str, list[SupportingDocumentEvidenceItem]] = {}
    for index, item in enumerate(supporting_items):
        if item.source_document_type != DocumentType.SERVICE_INVOICE:
            continue
        source_key = _supporting_item_source_identity(item) or f"unlinked-service-{index}"
        service_items_by_source.setdefault(source_key, []).append(item)
    for source_key, source_items in service_items_by_source.items():
        source_currency = supporting_currencies.get(source_key) or currency
        if _has_structured_service_ledger_fields(source_items):
            decision = _supporting_service_charge_decision(
                source_items,
                fallback_currency=source_currency,
                transaction_currency=currency,
                route_legs=route_legs,
            )
            if decision is not None:
                decisions.append(decision)
            continue
        for item in source_items:
            decision = _supporting_charge_decision(
                item,
                fallback_currency=source_currency,
                transaction_currency=currency,
                route_legs=route_legs,
            )
            if decision is not None:
                decisions.append(decision)
    for item in supporting_items:
        if item.source_document_type == DocumentType.SERVICE_INVOICE:
            continue
        decision = _supporting_charge_decision(
            item,
            fallback_currency=(supporting_currencies.get(_supporting_item_source_identity(item)) or currency),
            transaction_currency=currency,
            route_legs=route_legs,
        )
        if decision is not None:
            decisions.append(decision)
    return [_apply_charge_association(bundle, decision) for decision in decisions]


def _charge_association(
    bundle: DocumentBundle,
    source_document: str,
    *,
    evidence_refs: tuple[EvidenceProvenance, ...] | list[EvidenceProvenance] = (),
) -> _ChargeAssociation:
    """Resolve one charge source against the selected packet transaction.

    Immutable provenance identifiers are authoritative. A display filename is
    accepted only as a unique legacy migration key; duplicate names are never
    allowed to borrow another upload's approved valuation link.
    """

    transaction_id = bundle.primary_goods_document_id or bundle.bundle_id or "unscoped-transaction"
    if not bundle.documents:
        return _ChargeAssociation(
            transaction_id=transaction_id,
            status="linked",
            reason="Legacy single-transaction packet has no competing document scope.",
        )
    if not source_document:
        return _ChargeAssociation(
            transaction_id=transaction_id,
            status="review_required",
            reason="Charge source document is missing and cannot be linked to the selected transaction.",
        )

    stable_source_ids = {
        identifier
        for evidence in evidence_refs
        for identifier in (
            evidence.source_document_id,
            evidence.source_segment_id,
        )
        if identifier
    }
    if stable_source_ids:
        records: list[DocumentRecord] = []
        for stable_source_id in stable_source_ids:
            matches = [
                record for record in bundle.documents if stable_source_id in {record.document_id, record.segment_id}
            ]
            if len(matches) != 1:
                return _ChargeAssociation(
                    transaction_id=transaction_id,
                    status="review_required",
                    reason="Stable charge source ID does not resolve to exactly one packet document.",
                )
            if all(record is not matches[0] for record in records):
                records.append(matches[0])
    else:
        records = [
            record
            for record in bundle.documents
            if source_document in {record.filename, record.parent_filename}
        ]
        if len(records) > 1:
            return _ChargeAssociation(
                transaction_id=transaction_id,
                status="review_required",
                reason=("Legacy charge filename is ambiguous across packet documents; reviewer linkage is required."),
            )
    if len(records) != 1:
        reason = (
            "Charge evidence resolves to multiple source documents; linkage is ambiguous."
            if records
            else "Charge source is missing or ambiguous and has no unique legacy document mapping."
        )
        return _ChargeAssociation(
            transaction_id=transaction_id,
            status="review_required",
            reason=reason,
        )
    source_record = records[0]
    source_ids = {identifier for identifier in (source_record.document_id, source_record.segment_id) if identifier}
    primary_scope = set(bundle.primary_invoice_scope_documents(include_adjustments=True))
    if (
        source_record.document_id == bundle.primary_goods_document_id
        or source_record.segment_id == bundle.primary_goods_document_id
        or source_record.role.value == "primary_goods_invoice"
        or (not stable_source_ids and source_document in primary_scope)
    ):
        return _ChargeAssociation(
            transaction_id=transaction_id,
            status="linked",
            reason="Source belongs to the selected primary invoice scope.",
        )
    if not source_ids or not bundle.primary_goods_document_id:
        return _ChargeAssociation(
            transaction_id=transaction_id,
            status="review_required",
            reason="No stable document link associates this charge with the selected transaction.",
        )

    graph = bundle._resolved_entity_graph()
    source_entity_ids = {
        *source_ids,
        *(entity.entity_id for entity in graph.entities if entity.source_document_id in source_ids),
    }
    primary_document_ids = {
        identifier
        for identifier in (
            bundle.primary_goods_document_id,
            *(
                record.document_id or record.segment_id
                for record in bundle.documents
                if record.role.value == "primary_goods_invoice"
            ),
        )
        if identifier
    }
    primary_entity_ids = {
        *primary_document_ids,
        *(entity.entity_id for entity in graph.entities if entity.source_document_id in primary_document_ids),
    }
    approved_links = [
        link
        for link in graph.links
        if link.decision.value == "approved"
        and "valuation" in link.usable_for
        and link.shipment_linkage == "primary_current_shipment"
    ]
    if _graph_entities_connected(
        source_entity_ids,
        primary_entity_ids,
        approved_links,
    ):
        return _ChargeAssociation(
            transaction_id=transaction_id,
            status="linked",
            reason="Approved valuation link associates the source with the selected transaction.",
        )
    direct_links = [
        link
        for link in graph.links
        if (link.source_entity_id in source_entity_ids and link.target_entity_id in primary_entity_ids)
        or (link.target_entity_id in source_entity_ids and link.source_entity_id in primary_entity_ids)
    ]
    rejected = [
        link
        for link in direct_links
        if link.decision.value == "rejected" or link.shipment_linkage != "primary_current_shipment"
    ]
    if rejected:
        reasons = [reason for link in rejected for reason in link.exclusion_reasons]
        detail = "; ".join(dict.fromkeys(reasons)) or "document relationship was rejected"
        return _ChargeAssociation(
            transaction_id=transaction_id,
            status="excluded",
            reason=f"Source is excluded from the selected transaction: {detail}",
        )
    return _ChargeAssociation(
        transaction_id=transaction_id,
        status="review_required",
        reason="No stable document link approved for valuation associates the source with the selected transaction.",
    )


def _graph_entities_connected(
    source_entity_ids: set[str],
    target_entity_ids: set[str],
    links: list[EntityGraphLink],
) -> bool:
    """Return whether approved links connect either stable entity set."""

    if source_entity_ids & target_entity_ids:
        return True
    adjacency: dict[str, set[str]] = {}
    for link in links:
        source_id = link.source_entity_id
        target_id = link.target_entity_id
        if not source_id or not target_id:
            continue
        adjacency.setdefault(source_id, set()).add(target_id)
        adjacency.setdefault(target_id, set()).add(source_id)
    pending = list(source_entity_ids)
    visited = set(source_entity_ids)
    while pending:
        entity_id = pending.pop()
        for neighbour in adjacency.get(entity_id, set()):
            if neighbour in target_entity_ids:
                return True
            if neighbour not in visited:
                visited.add(neighbour)
                pending.append(neighbour)
    return False


def _apply_charge_association(
    bundle: DocumentBundle,
    decision: DeclarationValuationChargeDecision,
) -> DeclarationValuationChargeDecision:
    """Apply transaction linkage as a fail-closed charge-ledger boundary."""

    association = _charge_association(
        bundle,
        decision.source_document,
        evidence_refs=decision.evidence_refs,
    )
    updates: dict[str, object] = {
        "transaction_id": association.transaction_id,
        "association_status": association.status,
        "association_reason": association.reason,
    }
    if association.status == "review_required":
        reason = f"{decision.reason} {association.reason}"
        updates.update(
            decision="review_required",
            reason=reason,
            review_required=True,
            customs_value_decision="review_required",
            import_vat_decision="review_required",
            customs_value_reason=reason,
            import_vat_reason=reason,
            customs_value_review_required=True,
            import_vat_review_required=True,
        )
    elif association.status == "excluded":
        reason = f"{decision.reason} {association.reason}"
        preserve_reviewer_visible_candidate = (
            "pre-entry" in decision.reason
            and "post-entry" in decision.reason
            and (
                decision.review_required
                or any(
                    candidate == "review_required"
                    for candidate in (
                        decision.decision,
                        decision.customs_value_decision,
                        decision.import_vat_decision,
                    )
                )
            )
        )
        updates.update(
            decision="review_required" if preserve_reviewer_visible_candidate else "exclude",
            reason=reason,
            review_required=preserve_reviewer_visible_candidate,
            customs_value_decision=(
                "review_required" if preserve_reviewer_visible_candidate else "exclude"
            ),
            import_vat_decision=(
                "review_required" if preserve_reviewer_visible_candidate else "exclude"
            ),
            customs_value_reason=reason,
            import_vat_reason=reason,
            customs_value_review_required=preserve_reviewer_visible_candidate,
            import_vat_review_required=preserve_reviewer_visible_candidate,
        )
    return decision.model_copy(update=updates, deep=True)


def _has_structured_service_ledger_fields(
    items: list[SupportingDocumentEvidenceItem],
) -> bool:
    """Return whether service facts describe one net/tax/gross invoice ledger."""

    structured_tokens = (
        "service_net",
        "service_tax",
        "service_gross",
        "service_scope",
        "route_leg",
        "service_currency",
    )
    return any(any(token in item.field_key.casefold() for token in structured_tokens) for item in items)


def _supporting_service_charge_decision(
    items: list[SupportingDocumentEvidenceItem],
    *,
    fallback_currency: str,
    transaction_currency: str,
    route_legs: list[ShipmentRouteLeg],
) -> DeclarationValuationChargeDecision | None:
    """Collapse one service invoice's fields into one provenance-bearing charge."""

    facts = [item for item in items if item.kind == "declaration_fact"]
    if not facts:
        return None
    net = _supporting_service_money(facts, "net", fallback_currency=fallback_currency)
    gross = _supporting_service_money(facts, "gross", fallback_currency=fallback_currency)
    tax = _supporting_service_money(facts, "tax", fallback_currency=fallback_currency)
    primary = next(
        (
            item
            for token in (
                "net",
                "service_amount",
                "service_charge",
                "charge",
                "amount",
                "handling",
                "service",
                "gross",
                "total",
            )
            for item in facts
            if token in item.field_key.casefold()
            and "tax" not in item.field_key.casefold()
            and "currency" not in item.field_key.casefold()
        ),
        None,
    )
    if primary is None:
        return None

    ordered = sorted(facts, key=_service_fact_order)
    combined_text = "; ".join(
        f"{item.field_key.replace('.', ' ').replace('_', ' ')}: {item.value}"
        for item in ordered
        if item.value is not None and str(item.value) != ""
    )
    provenance = [record for item in ordered for record in _supporting_item_provenance(item)]
    synthetic = primary.model_copy(
        update={
            "value": combined_text,
            "excerpt": combined_text,
            "provenance": _dedupe_provenance(provenance),
            "requires_review": any(item.requires_review for item in facts),
        },
        deep=True,
    )
    decision = _supporting_charge_decision(
        synthetic,
        fallback_currency=fallback_currency,
        transaction_currency=transaction_currency,
        route_legs=route_legs,
    )
    if decision is None:
        return None
    scope = "; ".join(
        str(item.value)
        for item in ordered
        if item.value is not None
        and str(item.value) != ""
        and any(token in item.field_key.casefold() for token in ("scope", "route_leg"))
    )
    net_amount = net.amount if net is not None else decision.amount
    gross_amount = gross.amount if gross is not None else None
    tax_amount = tax.amount if tax is not None else decision.tax_amount
    tax_currency = tax.currency if tax is not None else decision.tax_currency
    return decision.model_copy(
        update={
            "amount": net_amount,
            "currency": (net.currency if net is not None and net.currency else decision.currency),
            "net_amount": net_amount,
            "gross_amount": gross_amount,
            "service_scope": scope,
            "tax_amount": tax_amount,
            "tax_currency": tax_currency,
            "evidence_refs": _dedupe_provenance(provenance),
        },
        deep=True,
    )


def _supporting_service_money(
    items: list[SupportingDocumentEvidenceItem],
    token: str,
    *,
    fallback_currency: str,
) -> _MoneyCandidate | None:
    """Return one explicitly labelled service-invoice monetary field."""

    item = next(
        (
            candidate
            for candidate in items
            if token in candidate.field_key.casefold() and "currency" not in candidate.field_key.casefold()
        ),
        None,
    )
    if item is None:
        return None
    return _money_candidate_from_supporting_text(
        str(item.value or ""),
        fallback_currency=fallback_currency,
    )


def _service_fact_order(item: SupportingDocumentEvidenceItem) -> tuple[int, str]:
    """Return deterministic field order for one service-invoice ledger record."""

    field = item.field_key.casefold()
    order = (
        0
        if "net" in field
        else 1
        if "tax" in field
        else 2
        if "gross" in field or "total" in field
        else 3
        if "currency" in field
        else 4
        if "scope" in field
        else 5
        if "route_leg" in field
        else 6
    )
    return order, field


def _dedupe_provenance(records: list[EvidenceProvenance]) -> list[EvidenceProvenance]:
    """Return source provenance in stable order without duplicate anchors."""

    seen: set[tuple[str, str, str, str, str, str, int | None, int | None]] = set()
    result: list[EvidenceProvenance] = []
    for record in records:
        key = (
            record.source_document_id,
            record.source_segment_id,
            record.source_document,
            record.source_type,
            record.field_path,
            record.excerpt,
            record.page_number,
            record.row_number,
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(record)
    return result


def _charge_evidence_reason(reason: str, candidate: _MoneyCandidate) -> str:
    """Append the upstream confirmation requirement to a charge reason."""

    if not candidate.requires_confirmation:
        return reason
    return f"{reason} The source evidence requires reviewer confirmation."


def _freight_charge_decision(
    freight: _MoneyCandidate,
    *,
    currency: str,
    incoterm: str | None,
    incoterm_named_place: str | None,
    multiple: bool,
    consumed: bool,
    route_legs: list[ShipmentRouteLeg],
) -> DeclarationValuationChargeDecision:
    """Build one source-backed freight treatment decision."""

    border_freight_included = _incoterm_price_includes_border_freight(
        incoterm,
        incoterm_named_place,
    )
    price_includes_freight = _incoterm_price_includes_named_place_freight(incoterm)
    route_context = _charge_route_context(freight, route_legs)
    currency_conflict = bool(currency and freight.currency and freight.currency != currency)
    route_allocation_required = (
        (incoterm or "").strip().upper() == "FCA"
        and not border_freight_included
        and route_context.border_scope not in {"pre_entry", "eu_border"}
    )
    incoterm_scope_review = price_includes_freight and not border_freight_included
    unconsumed = not border_freight_included and not price_includes_freight and not consumed
    reason = _charge_evidence_reason(
        (
            "The delivery term and named EU place indicate that border freight is already included; do not add it again."
            if border_freight_included
            else (
                "The Incoterm includes carriage to its named place, but that place does not establish EU-border "
                "coverage; keep the charge review-only until the remaining route is allocated."
            )
            if incoterm_scope_review
            else "Freight to the EU border is an Article 71 addition when not included in price."
        ),
        freight,
    )
    if route_allocation_required:
        reason = (
            f"{reason} Allocate the freight between pre-entry and post-entry "
            "route segments before customs-value or import-VAT treatment."
        )
    if unconsumed:
        reason = (
            f"{reason} This additional freight fact was not consumed by the "
            "deterministic valuation mapping; a reviewer must select or "
            "aggregate the applicable freight before use."
        )
    return DeclarationValuationChargeDecision(
        charge_id=_evidence_charge_id("freight-to-border", freight, multiple=multiple),
        section_key="cif_included_charges" if border_freight_included else "freight",
        label="Freight to the EU border",
        amount=freight.amount,
        currency=freight.currency or currency,
        source_document=freight.source_document or "source_not_recorded",
        source_field=freight.field_path or "valuation.freight_amount",
        decision=(
            "already_included"
            if border_freight_included
            else "review_required"
            if currency_conflict or unconsumed or route_allocation_required or incoterm_scope_review
            else "include"
        ),
        reason=reason,
        legal_category="UCC Article 71(1)(e)(i)",
        review_required=(
            freight.requires_confirmation
            or currency_conflict
            or unconsumed
            or route_allocation_required
            or incoterm_scope_review
            or not bool(freight.source_document)
        ),
        service_type="freight",
        route_segment=(
            "unallocated_pre_post_entry"
            if route_allocation_required
            else route_context.route_segment
            if route_context.route_leg_id
            else "to_eu_border"
        ),
        included_in_invoice="included" if price_includes_freight else "not_included",
        included_in_price="included" if price_includes_freight else "not_included",
        route_leg_id=route_context.route_leg_id,
        border_scope=(
            route_context.border_scope
            if route_context.route_leg_id
            else "unknown"
            if route_allocation_required
            else "eu_border"
        ),
        first_destination_scope=(route_context.first_destination_scope if route_context.route_leg_id else "unknown"),
        evidence_refs=list(freight.evidence_refs),
        customs_value_decision=(
            "already_included"
            if border_freight_included
            else "review_required"
            if currency_conflict or unconsumed or route_allocation_required or incoterm_scope_review
            else "include"
        ),
        import_vat_decision=(
            "review_required"
            if currency_conflict or unconsumed or route_allocation_required or incoterm_scope_review
            else "already_included"
        ),
        customs_value_reason=reason,
        import_vat_reason=(
            "Confirm the route allocation and first-destination treatment for the import-VAT base."
            if route_allocation_required or currency_conflict or unconsumed or incoterm_scope_review
            else "The freight is already represented in customs value and must not be added twice to import VAT."
        ),
        customs_value_review_required=(
            freight.requires_confirmation
            or currency_conflict
            or unconsumed
            or route_allocation_required
            or incoterm_scope_review
            or not bool(freight.source_document)
        ),
        import_vat_review_required=(
            freight.requires_confirmation
            or currency_conflict
            or unconsumed
            or route_allocation_required
            or incoterm_scope_review
            or not bool(freight.source_document)
        ),
    )


def _insurance_charge_decision(
    insurance: _MoneyCandidate,
    *,
    currency: str,
    incoterm: str | None,
    incoterm_named_place: str | None,
    multiple: bool,
    consumed: bool,
    route_legs: list[ShipmentRouteLeg],
    inclusion_decision: InsuranceInclusionDecision = InsuranceInclusionDecision.PENDING,
) -> DeclarationValuationChargeDecision:
    """Build one source-backed insurance treatment decision."""

    route_context = _charge_route_context(insurance, route_legs)
    if insurance.explicit_zero:
        reason = _charge_evidence_reason(
            "The source explicitly states that the shipment is not insured; the insurance addition is confirmed zero.",
            insurance,
        )
        return DeclarationValuationChargeDecision(
            charge_id="insurance-confirmed-zero",
            section_key="insurance",
            label="Insurance confirmed as zero",
            amount=Decimal("0"),
            currency=insurance.currency or currency,
            source_document=insurance.source_document or "source_not_recorded",
            source_field=insurance.field_path or "valuation.insurance_status",
            decision="exclude",
            reason=reason,
            legal_category="UCC Article 71(1)(e)(i)",
            review_required=not bool(insurance.source_document),
            service_type="insurance",
            route_segment=route_context.route_segment,
            included_in_invoice="not_included",
            included_in_price="not_included",
            route_leg_id=route_context.route_leg_id,
            border_scope=route_context.border_scope,
            first_destination_scope=route_context.first_destination_scope,
            evidence_refs=list(insurance.evidence_refs),
            customs_value_decision="exclude",
            import_vat_decision="exclude",
            customs_value_reason=reason,
            import_vat_reason="No insurance premium exists for the import-VAT base.",
            customs_value_review_required=not bool(insurance.source_document),
            import_vat_review_required=not bool(insurance.source_document),
        )

    border_insurance_included = _incoterm_price_includes_border_insurance(
        incoterm,
        incoterm_named_place,
    )
    price_includes_insurance = _incoterm_price_includes_named_place_insurance(incoterm)
    incoterm_scope_review = price_includes_insurance and not border_insurance_included
    insured_value = _insurance_fact_is_insured_amount(insurance)
    currency_conflict = bool(currency and insurance.currency and insurance.currency != currency)
    unconsumed = not border_insurance_included and not price_includes_insurance and not consumed
    inclusion_pending = inclusion_decision is InsuranceInclusionDecision.PENDING
    inclusion_excluded = inclusion_decision is InsuranceInclusionDecision.EXCLUDE
    explicitly_included = inclusion_decision is InsuranceInclusionDecision.INCLUDE
    explicitly_already_included = inclusion_decision is InsuranceInclusionDecision.ALREADY_INCLUDED
    evidence_confirmation_pending = insurance.requires_confirmation and inclusion_pending
    reason = _charge_evidence_reason(
        (
            "CIF/CIP price to the named EU place already includes the insurance premium, so do not add it again."
            if border_insurance_included and not insured_value
            else (
                "The Incoterm includes insurance to its named place, but EU-border coverage is not established; "
                "keep the premium review-only until the remaining route is confirmed."
            )
            if incoterm_scope_review and not insured_value
            else "Confirm that the source amount is an insurance premium rather than the insured goods value."
            if insured_value
            else "Confirm whether this insurance premium should be included, excluded, or treated as already included."
            if inclusion_pending
            else "Insurance to the EU border is an Article 71 addition when not included in price."
        ),
        insurance,
    )
    if unconsumed:
        reason = (
            f"{reason} This additional insurance fact was not consumed by the "
            "deterministic valuation mapping; a reviewer must select or "
            "aggregate the applicable insurance before use."
        )
    return DeclarationValuationChargeDecision(
        charge_id=_evidence_charge_id(
            "insurance-to-border",
            insurance,
            multiple=multiple,
        ),
        section_key="cif_included_charges" if border_insurance_included else "insurance",
        label="Insurance to the EU border",
        amount=insurance.amount,
        currency=insurance.currency or currency,
        source_document=insurance.source_document or "source_not_recorded",
        source_field=insurance.field_path or "valuation.insurance_amount",
        decision=(
            "review_required"
            if insured_value or currency_conflict or unconsumed or incoterm_scope_review
            else "exclude"
            if inclusion_excluded
            else "already_included"
            if border_insurance_included or explicitly_already_included
            else "review_required"
            if inclusion_pending
            else "include"
            if explicitly_included
            else "review_required"
        ),
        reason=reason,
        legal_category="UCC Article 71(1)(e)(i)",
        review_required=(
            insured_value
            or inclusion_pending
            or evidence_confirmation_pending
            or currency_conflict
            or unconsumed
            or incoterm_scope_review
            or not bool(insurance.source_document)
        ),
        service_type="insurance",
        route_segment=(route_context.route_segment if route_context.route_leg_id else "to_eu_border"),
        included_in_invoice="included" if price_includes_insurance else "not_included",
        included_in_price="included" if price_includes_insurance else "not_included",
        route_leg_id=route_context.route_leg_id,
        border_scope=(route_context.border_scope if route_context.route_leg_id else "eu_border"),
        first_destination_scope=route_context.first_destination_scope,
        evidence_refs=list(insurance.evidence_refs),
        amount_semantic_level="insured_value" if insured_value else "premium_or_cost",
        inclusion_decision=(
            "pending"
            if insured_value
            else "exclude"
            if inclusion_excluded
            else "already_included"
            if border_insurance_included or explicitly_already_included
            else "pending"
            if inclusion_pending
            else "include"
        ),
        customs_value_decision=(
            "review_required"
            if insured_value or currency_conflict or unconsumed or incoterm_scope_review
            else "exclude"
            if inclusion_excluded
            else "already_included"
            if border_insurance_included or explicitly_already_included
            else "review_required"
            if inclusion_pending
            else "include"
            if explicitly_included
            else "review_required"
        ),
        import_vat_decision=(
            "review_required"
            if insured_value or currency_conflict or unconsumed or incoterm_scope_review
            else "exclude"
            if inclusion_excluded
            else "already_included"
            if border_insurance_included or explicitly_already_included
            else "review_required"
            if inclusion_pending
            else "already_included"
        ),
        customs_value_reason=reason,
        import_vat_reason=(
            "Confirm the source is an insurance premium and verify its import-VAT treatment."
            if insured_value or inclusion_pending or currency_conflict or unconsumed or incoterm_scope_review
            else "The insurance is already represented in customs value and must not be added twice to import VAT."
        ),
        customs_value_review_required=(
            insured_value
            or inclusion_pending
            or evidence_confirmation_pending
            or currency_conflict
            or unconsumed
            or incoterm_scope_review
            or not bool(insurance.source_document)
        ),
        import_vat_review_required=(
            insured_value
            or inclusion_pending
            or evidence_confirmation_pending
            or currency_conflict
            or unconsumed
            or incoterm_scope_review
            or not bool(insurance.source_document)
        ),
    )


def _evidence_charge_id(
    prefix: str,
    candidate: _MoneyCandidate,
    *,
    multiple: bool,
) -> str:
    """Return a stable evidence-derived ID when a charge family has many facts."""

    if not multiple:
        return prefix
    identity = "\x1f".join(
        (
            _money_candidate_source_identity(candidate),
            candidate.field_path,
            _format_decimal(candidate.amount),
            candidate.currency,
            candidate.excerpt,
            candidate.source_type,
        )
    )
    return f"{prefix}-{sha256(identity.encode('utf-8')).hexdigest()[:16]}"


def _supporting_source_currencies(
    items: list[SupportingDocumentEvidenceItem],
) -> dict[str, str]:
    """Return unambiguous currency facts keyed by immutable source identity."""

    currencies: dict[str, set[str]] = {}
    for item in items:
        source_identity = _supporting_item_source_identity(item)
        if not source_identity or "currency" not in item.field_key.casefold():
            continue
        currency = _currency_from_text(str(item.value or "")) or _currency_from_text(item.excerpt)
        if currency:
            currencies.setdefault(source_identity, set()).add(currency)
    return {
        source_document: next(iter(source_currencies))
        for source_document, source_currencies in currencies.items()
        if len(source_currencies) == 1
    }


def _supporting_item_source_identity(
    item: SupportingDocumentEvidenceItem,
) -> str:
    """Return stable supporting-document identity with legacy name fallback."""

    stable_ids = {
        identifier
        for identifier in (
            item.source_document_id,
            *(provenance.source_document_id or provenance.source_segment_id for provenance in item.provenance),
        )
        if identifier
    }
    if len(stable_ids) == 1:
        return next(iter(stable_ids))
    if len(stable_ids) > 1:
        # Keep a multi-source item isolated and deterministic. Association will
        # still fail closed because it cannot resolve to one source record.
        identity = "\x1f".join(sorted(stable_ids))
        return f"ambiguous:{sha256(identity.encode('utf-8')).hexdigest()[:16]}"
    return item.source_document


def _supporting_item_provenance(
    item: SupportingDocumentEvidenceItem,
) -> list[EvidenceProvenance]:
    """Return source provenance, synthesizing only stable audit metadata."""

    if item.provenance:
        records = [
            evidence
            if evidence.source_document_id or evidence.source_segment_id or not item.source_document_id
            else evidence.model_copy(
                update={"source_document_id": item.source_document_id},
                deep=True,
            )
            for evidence in item.provenance
        ]
        provenance_ids = {
            evidence.source_document_id or evidence.source_segment_id
            for evidence in records
            if evidence.source_document_id or evidence.source_segment_id
        }
        if item.source_document_id and item.source_document_id not in provenance_ids:
            records.append(
                EvidenceProvenance(
                    source_document=item.source_document,
                    source_document_id=item.source_document_id,
                    source_type=item.source_document_type.value,
                    field_path=item.field_key,
                    excerpt=item.excerpt,
                )
            )
        return records
    return [
        EvidenceProvenance(
            source_document=item.source_document,
            source_document_id=item.source_document_id,
            source_type=item.source_document_type.value,
            field_path=item.field_key,
            excerpt=item.excerpt,
        )
    ]


def _supporting_charge_decision(
    item: SupportingDocumentEvidenceItem,
    *,
    fallback_currency: str,
    transaction_currency: str,
    route_legs: list[ShipmentRouteLeg],
) -> DeclarationValuationChargeDecision | None:
    """Return an explicit non-goods decision for one supporting charge fact."""

    if item.kind != "declaration_fact":
        return None
    if item.source_document_type == DocumentType.PAYMENT_ORDER:
        # Payment evidence may corroborate an invoice link, but it cannot create
        # an independent customs-value/import-VAT charge.
        return None
    semantic_text = " ".join(
        part
        for part in (
            item.field_key,
            str(item.value or ""),
        )
        if part
    )
    normalized = semantic_text.casefold().replace("-", "_")
    normalized_field = item.field_key.casefold().replace("-", "_")

    if any(
        token in normalized
        for token in (
            "post_import",
            "after import",
            "after entry",
            "internal_eu",
            "post_arrival",
            "post-arrival",
            "destination_charge",
            "destination charge",
        )
    ):
        section_key = "post_import_transport"
        label = "Post-import inland transport"
        legal_category = "UCC Article 72(a)"
        reason = "Transport after entry into the Union customs territory is excluded from customs value."
        review_required = item.requires_review
        charge_decision: ValuationChargeDecision = "exclude"
        service_type = "post_import_transport"
        route_segment = "post_entry"
        included_in_invoice = "unknown"
        customs_value_decision: ValuationChargeDecision = "exclude"
        import_vat_decision: ValuationChargeDecision = "review_required"
        customs_value_reason = reason
        import_vat_reason = (
            "Confirm whether the post-entry cost is incurred up to the first "
            "destination or another known destination for import-VAT purposes."
        )
        customs_value_review_required = item.requires_review
        import_vat_review_required = True
    elif any(token in normalized for token in ("inland transport", "inland_transport")):
        section_key = "freight"
        label = "Inland transport with unconfirmed route"
        legal_category = "UCC Articles 71(1)(e) and 72(a) route review"
        reason = (
            "Confirm whether the inland leg occurred before or after entry into "
            "the Union customs territory before including or excluding it."
        )
        review_required = True
        charge_decision = "review_required"
        service_type = "freight"
        route_segment = "unknown"
        included_in_invoice = "unknown"
        customs_value_decision = "review_required"
        import_vat_decision = "review_required"
        customs_value_reason = reason
        import_vat_reason = "Confirm the route segment and first destination before deciding import-VAT inclusion."
        customs_value_review_required = True
        import_vat_review_required = True
    elif any(
        token in normalized
        for token in (
            "vat_only",
            "vat-only",
            "vat base",
            "first_destination",
            "first destination",
        )
    ):
        section_key = "vat_only_charges"
        label = "VAT-base supporting charge"
        legal_category = "Import VAT base support (not Article 70 goods price)"
        reason = (
            "Retain the amount for VAT review without treating the service charge as commercial-invoice goods value."
        )
        review_required = item.requires_review
        charge_decision = "exclude"
        service_type = "vat_only_service"
        route_segment = (
            "first_destination" if "first_destination" in normalized or "first destination" in normalized else "unknown"
        )
        included_in_invoice = "not_included"
        customs_value_decision = "exclude"
        import_vat_decision = "review_required" if item.requires_review else "include"
        customs_value_reason = reason
        import_vat_reason = "Retain this service charge only in the import-VAT ledger, subject to source review."
        customs_value_review_required = item.requires_review
        import_vat_review_required = item.requires_review
    elif any(
        token in normalized_field
        for token in (
            "handling_amount",
            "handling_charge",
            "handling_cost",
            "port_charge",
            "port_fee",
            "port_handling",
            "port_service",
            "service_charge",
            "service_fee",
            "terminal_charge",
            "terminal_cost",
            "terminal_fee",
        )
    ) or (
        item.bucket == SupportingEvidenceBucket.SERVICE_CHARGES
        and any(token in normalized_field for token in ("amount", "charge", "cost", "fee", "total", "value"))
    ):
        section_key = "port_service_charges"
        label = "Port or service charge"
        legal_category = "UCC Article 71(1)(e) applicability review"
        reason = (
            "Exclude from Article 70 goods price unless a reviewer confirms the "
            "charge is a pre-entry transport, loading, or handling addition."
        )
        review_required = True
        charge_decision = "exclude"
        service_type = (
            "terminal_handling" if "terminal" in normalized_field or "handling" in normalized_field else "other_service"
        )
        route_segment = "unknown"
        included_in_invoice = "unknown"
        customs_value_decision = "exclude"
        import_vat_decision = "review_required"
        customs_value_reason = reason
        import_vat_reason = (
            "Confirm whether the service was incurred up to the first destination "
            "or another known destination before import-VAT inclusion."
        )
        customs_value_review_required = True
        import_vat_review_required = True
    else:
        return None

    value_text = str(item.value or "")
    charge_value_text = re.split(
        r"\b(?:VAT|tax)\s+amount\b",
        value_text,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    money = _money_candidate_from_supporting_text(
        charge_value_text,
        fallback_currency=fallback_currency,
    )
    if money is not None and _currency_from_text(value_text) is None:
        excerpt_currency = _currency_from_text(item.excerpt)
        if excerpt_currency is not None:
            money = _MoneyCandidate(
                amount=money.amount,
                currency=excerpt_currency,
            )
    if money is None:
        charge_excerpt = re.split(
            r"\b(?:VAT|tax)\s+amount\b",
            item.excerpt,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        money = _money_candidate_from_supporting_text(
            charge_excerpt,
            fallback_currency=fallback_currency,
        )
    if money is None:
        return None
    money = _MoneyCandidate(
        amount=money.amount,
        currency=money.currency,
        source_document=item.source_document,
        field_path=item.field_key,
        excerpt=" ".join(part for part in (semantic_text, item.excerpt) if part),
        source_type=item.source_document_type.value,
        requires_confirmation=item.requires_review,
        evidence_refs=tuple(item.provenance),
    )
    route_context = _charge_route_context(money, route_legs)
    if not route_context.route_leg_id:
        route_context = _context_from_route_segment(route_segment)
    currency_conflict = bool(transaction_currency and money.currency and money.currency != transaction_currency)
    if currency_conflict:
        reason = (
            f"{reason} Source currency {money.currency} differs from transaction "
            f"currency {transaction_currency}; confirm the conversion basis."
        )
        customs_value_reason = reason
        import_vat_reason = f"{import_vat_reason} Confirm the currency conversion basis."
        customs_value_review_required = True
        import_vat_review_required = True

    tax_amount, tax_currency, tax_rate = _supporting_tax_fields(
        item,
        fallback_currency=money.currency or fallback_currency,
    )
    evidence_refs = _supporting_item_provenance(item)

    return DeclarationValuationChargeDecision(
        charge_id=_supporting_charge_id(item, money),
        section_key=section_key,
        label=label,
        amount=money.amount,
        currency=money.currency or fallback_currency,
        source_document=item.source_document or "source_not_recorded",
        source_field=item.field_key,
        decision=charge_decision,
        reason=reason,
        legal_category=legal_category,
        review_required=(review_required or currency_conflict or not bool(item.source_document)),
        service_type=service_type,
        route_segment=(route_context.route_segment if route_context.route_leg_id else route_segment),
        included_in_invoice=included_in_invoice,
        included_in_price=included_in_invoice,
        route_leg_id=route_context.route_leg_id,
        border_scope=route_context.border_scope,
        first_destination_scope=route_context.first_destination_scope,
        tax_amount=tax_amount,
        tax_currency=tax_currency,
        tax_rate=tax_rate,
        evidence_refs=evidence_refs,
        customs_value_decision=customs_value_decision,
        import_vat_decision=import_vat_decision,
        customs_value_reason=customs_value_reason,
        import_vat_reason=import_vat_reason,
        customs_value_review_required=(
            customs_value_review_required or currency_conflict or not bool(item.source_document)
        ),
        import_vat_review_required=(import_vat_review_required or currency_conflict or not bool(item.source_document)),
    )


def _supporting_tax_fields(
    item: SupportingDocumentEvidenceItem,
    *,
    fallback_currency: str,
) -> tuple[Decimal | None, str, Decimal | None]:
    """Extract separately labelled tax amount/rate without changing charge value."""

    text = " ".join(part for part in (str(item.value or ""), item.excerpt) if part)
    rate_match = re.search(
        r"\b(?:VAT|tax)\b[^%;]{0,30}?(?P<rate>\d+(?:[.,]\d+)?)\s*%",
        text,
        flags=re.IGNORECASE,
    )
    tax_rate = Decimal(rate_match.group("rate").replace(",", ".")) if rate_match is not None else None
    amount_match = re.search(
        r"\b(?:VAT|tax)\s+amount\s*[:=]?\s*"
        r"(?P<amount>[-\u2212]?\s*\d(?:[\d\s.,]*\d)?)\s*"
        r"(?P<currency>\b[A-Z]{3}\b|€|\$|£|\bEuro\b)",
        text,
        flags=re.IGNORECASE,
    )
    if amount_match is None:
        return None, "", tax_rate
    candidate = _money_candidate_from_shared_parser(
        f"{amount_match.group('amount')} {amount_match.group('currency')}",
        fallback_currency=fallback_currency,
    )
    if candidate is None:
        return None, "", tax_rate
    return candidate.amount, candidate.currency or fallback_currency, tax_rate


def _supporting_charge_id(
    item: SupportingDocumentEvidenceItem,
    money: _MoneyCandidate,
) -> str:
    """Return an order-independent audit identifier for a supporting charge."""

    identity = "\x1f".join(
        (
            _supporting_item_source_identity(item),
            item.field_key,
            _format_decimal(money.amount),
            money.currency,
            item.excerpt,
            "\x1e".join(
                sorted(
                    "\x1d".join(
                        (
                            provenance.source_document_id,
                            provenance.source_segment_id,
                            provenance.source_document,
                            provenance.source_type,
                            provenance.field_path,
                            str(provenance.page_number or ""),
                            str(provenance.table_id or ""),
                            str(provenance.row_number or ""),
                            str(provenance.line_number or ""),
                            provenance.excerpt,
                        )
                    )
                    for provenance in item.provenance
                )
            ),
        )
    )
    return f"support-charge-{sha256(identity.encode('utf-8')).hexdigest()[:16]}"


def _freight_mapping_from_bundle(
    bundle: DocumentBundle,
    *,
    currency: str,
    incoterm: str | None,
    incoterm_named_place: str | None,
) -> _FreightMapping:
    candidates = _money_candidates(
        [
            *bundle.valuation_evidence.freight_amounts,
            *bundle.transport_evidence.freight_amounts,
        ],
        fallback_currency=(_fact_text(bundle.declaration_facts.currencies.freight_currency) or currency),
    )
    freight = next(
        (
            candidate
            for candidate in candidates
            if _charge_association(
                bundle,
                candidate.source_document,
                evidence_refs=candidate.evidence_refs,
            ).status
            == "linked"
        ),
        None,
    )
    if freight is None:
        return _FreightMapping(notes=("freight_not_mapped_selected_transaction_scope",) if candidates else ())

    route_context = _charge_route_context(
        freight,
        transport_route_legs_from_bundle(bundle),
    )
    if _incoterm_price_includes_border_freight(incoterm, incoterm_named_place):
        return _FreightMapping(
            notes=(
                f"freight_not_added_incoterm={incoterm}",
                (f"freight_observed={_format_decimal(freight.amount)} {freight.currency}"),
            )
        )
    if _incoterm_price_includes_named_place_freight(incoterm):
        return _FreightMapping(
            notes=(
                f"freight_not_added_pending_named_place_route_scope={incoterm}",
                (f"freight_observed={_format_decimal(freight.amount)} {freight.currency}"),
            )
        )
    if currency and freight.currency and freight.currency != currency:
        return _FreightMapping(
            notes=((f"freight_currency_review_required={freight.currency}_vs_transaction_{currency}"),)
        )
    if (incoterm or "").strip().upper() == "FCA" and route_context.border_scope not in {"pre_entry", "eu_border"}:
        policy = apply_unsplit_freight_policy(
            freight_to_eu_border=None,
            freight_internal_eu=None,
            freight_split_detected=False,
            freight_total=freight.amount,
        )
        return _FreightMapping(
            freight_to_eu_border=policy.freight_to_eu_border,
            freight_internal_eu=policy.freight_internal_eu,
            freight_split_detected=policy.freight_split_detected,
            notes=(
                (
                    "freight_route_allocation_required=pre_entry_vs_post_entry; "
                    f"observed={_format_decimal(freight.amount)} {freight.currency}"
                ),
                *policy.warnings,
                *((policy.assumption_code,) if policy.assumption_code else ()),
            )
        )

    policy = apply_unsplit_freight_policy(
        freight_to_eu_border=None,
        freight_internal_eu=None,
        freight_split_detected=False,
        freight_total=freight.amount,
    )
    notes = [
        f"freight_mapped={_format_decimal(freight.amount)} {freight.currency}",
        *policy.warnings,
    ]
    if policy.assumption_code:
        notes.append(policy.assumption_code)
    return _FreightMapping(
        freight_to_eu_border=policy.freight_to_eu_border,
        freight_internal_eu=policy.freight_internal_eu,
        freight_split_detected=policy.freight_split_detected,
        notes=tuple(notes),
    )


def _insurance_mapping_from_bundle(
    bundle: DocumentBundle,
    *,
    currency: str,
    incoterm: str | None,
    incoterm_named_place: str | None,
) -> _InsuranceMapping:
    insurance_candidates = _money_candidates(
        bundle.valuation_evidence.insurance_amounts,
        fallback_currency=currency,
    )
    insurance = next(
        (
            candidate
            for candidate in insurance_candidates
            if _charge_association(
                bundle,
                candidate.source_document,
                evidence_refs=candidate.evidence_refs,
            ).status
            == "linked"
        ),
        None,
    )
    explicit_zero = _explicit_zero_insurance_candidate(bundle, fallback_currency=currency)
    if (
        explicit_zero is not None
        and _charge_association(
            bundle,
            explicit_zero.source_document,
            evidence_refs=explicit_zero.evidence_refs,
        ).status
        != "linked"
    ):
        explicit_zero = None
    if explicit_zero is not None and (insurance is None or insurance.amount == 0):
        return _InsuranceMapping(
            insurance_cost=Decimal("0"),
            status="confirmed_zero",
            notes=("insurance_confirmed_zero=explicit_not_insured_evidence",),
        )
    if insurance is None:
        if insurance_candidates:
            return _InsuranceMapping(
                status="needs_review",
                notes=("insurance_transaction_scope_review_required",),
            )
        return _InsuranceMapping()
    typed_insurance = _typed_insurance_amount_for_candidate(bundle, insurance)
    if _insurance_fact_is_insured_amount(insurance):
        return _InsuranceMapping(
            status="needs_review",
            notes=(
                (f"insurance_amount_treated_as_insured_value={_format_decimal(insurance.amount)} {insurance.currency}"),
            ),
        )
    if _incoterm_price_includes_border_insurance(incoterm, incoterm_named_place):
        return _InsuranceMapping(
            status="included_in_price",
            notes=(
                f"insurance_not_added_incoterm={incoterm}",
                (f"insurance_premium_observed={_format_decimal(insurance.amount)} {insurance.currency}"),
            ),
        )
    if _incoterm_price_includes_named_place_insurance(incoterm):
        return _InsuranceMapping(
            status="needs_review",
            notes=(
                f"insurance_not_added_pending_named_place_route_scope={incoterm}",
                (f"insurance_premium_observed={_format_decimal(insurance.amount)} {insurance.currency}"),
            ),
        )
    if typed_insurance is None:
        return _InsuranceMapping(
            status="needs_review",
            notes=("insurance_semantic_level_and_inclusion_decision_required",),
        )
    if not insurance.currency or not insurance.source_document or not insurance.evidence_refs:
        return _InsuranceMapping(
            status="needs_review",
            notes=("insurance_currency_scope_source_and_semantic_level_required",),
        )
    if typed_insurance.inclusion_decision is InsuranceInclusionDecision.PENDING:
        return _InsuranceMapping(
            status="needs_review",
            notes=("insurance_inclusion_decision_required",),
        )
    if typed_insurance.inclusion_decision is InsuranceInclusionDecision.EXCLUDE:
        return _InsuranceMapping(
            status="excluded",
            notes=("insurance_excluded_by_reviewed_inclusion_decision",),
        )
    if typed_insurance.inclusion_decision is InsuranceInclusionDecision.ALREADY_INCLUDED:
        return _InsuranceMapping(
            status="included_in_price",
            notes=("insurance_already_included_by_reviewed_inclusion_decision",),
        )
    if currency and insurance.currency and insurance.currency != currency:
        return _InsuranceMapping(
            status="needs_review",
            notes=((f"insurance_currency_review_required={insurance.currency}_vs_transaction_{currency}"),),
        )
    return _InsuranceMapping(
        insurance_cost=insurance.amount,
        status="premium_observed",
        notes=(f"insurance_premium_mapped={_format_decimal(insurance.amount)} {insurance.currency}",),
    )


def _typed_insurance_amount_for_candidate(
    bundle: DocumentBundle,
    candidate: _MoneyCandidate,
) -> InsuranceMonetaryFact | None:
    """Return the typed premium contract corresponding to one money candidate."""

    candidate_identity = _money_candidate_source_identity(candidate)
    for insurance_document in bundle.valuation_evidence.insurance_documents:
        typed_amount = insurance_document.premium_or_cost
        if typed_amount is None:
            continue
        typed_candidate = _money_candidate_from_evidence_fact(
            typed_amount.amount,
            fallback_currency=typed_amount.currency,
        )
        if typed_candidate is None:
            continue
        if (
            typed_candidate.amount == candidate.amount
            and typed_candidate.currency == candidate.currency
            and _money_candidate_source_identity(typed_candidate) == candidate_identity
        ):
            return typed_amount
    return None


def _explicit_zero_insurance_candidate(
    bundle: DocumentBundle,
    *,
    fallback_currency: str,
) -> _MoneyCandidate | None:
    """Return source-backed zero when the packet explicitly says not insured."""

    for fact in bundle.valuation_evidence.insurance_amounts:
        text = _evidence_fact_text(fact)
        if _EXPLICIT_ZERO_INSURANCE_RE.search(text) is None:
            continue
        provenance = fact.provenance[0] if fact.provenance else None
        return _MoneyCandidate(
            amount=Decimal("0"),
            currency=normalize_monetary_currency(fallback_currency) or "",
            source_document=provenance.source_document if provenance is not None else "",
            field_path=provenance.field_path if provenance is not None else fact.key,
            excerpt=provenance.excerpt if provenance is not None else text,
            source_type=provenance.source_type if provenance is not None else "",
            requires_confirmation=fact.requires_confirmation,
            evidence_refs=tuple(fact.provenance),
            explicit_zero=True,
        )
    for item in bundle.supporting_evidence_store.all_items():
        if "insurance" not in item.field_key.casefold():
            continue
        text = " ".join(part for part in (str(item.value or ""), item.excerpt) if part)
        if _EXPLICIT_ZERO_INSURANCE_RE.search(text) is None:
            continue
        return _MoneyCandidate(
            amount=Decimal("0"),
            currency=normalize_monetary_currency(fallback_currency) or "",
            source_document=item.source_document,
            field_path=item.field_key,
            excerpt=item.excerpt or text,
            source_type=item.source_document_type.value,
            requires_confirmation=item.requires_review,
            evidence_refs=tuple(_supporting_item_provenance(item)),
            explicit_zero=True,
        )
    return None


def _credit_note_adjustments_from_bundle(
    bundle: DocumentBundle,
    *,
    currency: str,
) -> list[DeclarationValuationAdjustment]:
    scope_documents = set(bundle.primary_invoice_scope_documents(include_adjustments=True))
    adjustments: list[DeclarationValuationAdjustment] = []
    invoice = bundle.declaration_facts.invoice
    inline_credits = [r for r in invoice.amount_records if r.amount.key == "invoice.credit_amount"]
    if inline_credits:
        from customs_assistant.batch.document_intelligence.fact_resolution import reconcile_fact_amounts

        reconciled = reconcile_fact_amounts(bundle).passed
        total_documents = {a.source_document for a in invoice.total_amount.anchors} if invoice.total_amount else set()
        seen: set[str] = set()
        for record in inline_credits:
            candidate = _money_candidate_from_declaration_fact(record.amount, fallback_currency=currency)
            if candidate is None or record.record_id in seen:
                continue
            seen.add(record.record_id)
            applies = (
                reconciled and record.complete and candidate.amount > 0
                and candidate.currency == currency and candidate.source_document in total_documents
            )
            adjustments.append(DeclarationValuationAdjustment(
                adjustment_id=record.record_id, adjustment_type="credit_note",
                amount=candidate.amount, currency=candidate.currency or currency, sign="subtract",
                source_document=candidate.source_document,
                reason="Credit printed in the invoice total reconciliation." if applies else "Invoice credit requires source reconciliation.",
                reviewer_status="applied" if applies else "needs_review",
                evidence_refs=list(candidate.evidence_refs),
            ))
        # The invoice already accounts for these credits. A separately attached
        # copy of the credit note must not reduce the same transaction twice.
        return adjustments
    for index, line in enumerate(bundle.declaration_facts.goods.lines, 1):
        if line.source_document_type != DocumentType.CREDIT_NOTE:
            continue
        candidate = _money_candidate_from_declaration_fact(
            line.value,
            fallback_currency=_fact_text(line.currency) or currency,
        )
        if candidate is None:
            continue
        source_documents = {
            anchor.source_document for fact in line.facts() for anchor in fact.anchors if anchor.source_document
        }
        tied_to_primary = not scope_documents or bool(source_documents & scope_documents)
        if currency and candidate.currency and candidate.currency != currency:
            reviewer_status = "needs_review"
            reason = "Credit note currency differs from transaction currency."
        elif not tied_to_primary:
            reviewer_status = "needs_review"
            reason = "Credit note is not tied to the selected primary invoice scope."
        else:
            reviewer_status = "applied"
            reason = "Credit note in primary invoice scope reduces transaction value."
        adjustments.append(
            DeclarationValuationAdjustment(
                adjustment_id=f"credit-note-{index:03d}",
                adjustment_type="credit_note",
                amount=candidate.amount,
                currency=candidate.currency or currency,
                sign="subtract",
                source_document=candidate.source_document,
                reason=reason,
                reviewer_status=reviewer_status,
                evidence_refs=list(candidate.evidence_refs),
            )
        )
    return adjustments


def _apply_valuation_adjustments_to_lines(
    lines: list[DeclarationValuationLineInput],
    adjustments: list[DeclarationValuationAdjustment],
) -> list[DeclarationValuationLineInput]:
    applied_credit = sum(
        (
            adjustment.amount
            for adjustment in adjustments
            if adjustment.adjustment_type == "credit_note"
            and adjustment.sign == "subtract"
            and adjustment.reviewer_status == "applied"
        ),
        Decimal("0"),
    )
    if applied_credit <= 0 or not lines:
        return lines
    basis = [line.invoice_value for line in lines]
    total = sum(basis, Decimal("0"))
    if total <= 0:
        return lines
    remaining = applied_credit
    adjusted: list[DeclarationValuationLineInput] = []
    for index, line in enumerate(lines):
        if index == len(lines) - 1:
            share = remaining
        else:
            share = (applied_credit * line.invoice_value / total).quantize(
                Decimal("0.01"),
            )
            remaining -= share
        new_value = max(Decimal("0"), line.invoice_value - share)
        references = [
            *line.source_references,
            "valuation_adjustment:credit_note",
        ]
        adjusted.append(
            line.model_copy(
                update={
                    "invoice_value": new_value,
                    "source_references": list(dict.fromkeys(references)),
                },
                deep=True,
            )
        )
    return adjusted


def _money_candidates(
    facts: list[EvidenceFact],
    *,
    fallback_currency: str,
) -> list[_MoneyCandidate]:
    """Return all distinct document-derived money candidates in source order."""

    seen: set[tuple[Decimal, str, str, str, str]] = set()
    candidates: list[_MoneyCandidate] = []
    for fact in facts:
        candidate = _money_candidate_from_evidence_fact(
            fact,
            fallback_currency=fallback_currency,
        )
        if candidate is None:
            continue
        key = (
            candidate.amount,
            candidate.currency,
            _money_candidate_source_identity(candidate),
            candidate.field_path,
            candidate.excerpt,
        )
        if key in seen:
            continue
        seen.add(key)
        candidates.append(candidate)
    return candidates


def _money_candidate_source_identity(candidate: _MoneyCandidate) -> str:
    """Return a stable charge source identity for grouping and audit IDs."""

    stable_ids = {
        evidence.source_document_id or evidence.source_segment_id
        for evidence in candidate.evidence_refs
        if evidence.source_document_id or evidence.source_segment_id
    }
    if len(stable_ids) == 1:
        return next(iter(stable_ids))
    if len(stable_ids) > 1:
        identity = "\x1f".join(sorted(stable_ids))
        return f"ambiguous:{sha256(identity.encode('utf-8')).hexdigest()[:16]}"
    return candidate.source_document


def _money_candidate_from_evidence_fact(
    fact: EvidenceFact,
    *,
    fallback_currency: str,
) -> _MoneyCandidate | None:
    candidate = _money_candidate_from_text(
        _evidence_fact_text(fact),
        fallback_currency=fallback_currency,
    )
    if candidate is None:
        return None
    provenance = fact.provenance[0] if fact.provenance else None
    return _MoneyCandidate(
        amount=candidate.amount,
        currency=candidate.currency,
        source_document=provenance.source_document if provenance is not None else "",
        field_path=provenance.field_path if provenance is not None else fact.key,
        excerpt=provenance.excerpt if provenance is not None else "",
        source_type=provenance.source_type if provenance is not None else "",
        requires_confirmation=fact.requires_confirmation,
        evidence_refs=tuple(fact.provenance),
    )


def _money_candidate_from_declaration_fact(
    fact: DeclarationFact | None,
    *,
    fallback_currency: str,
) -> _MoneyCandidate | None:
    if fact is None:
        return None
    candidate = _money_candidate_from_text(
        _fact_text(fact) or "",
        fallback_currency=fallback_currency,
    )
    if candidate is None:
        return None
    anchor = fact.anchors[0] if fact.anchors else None
    return _MoneyCandidate(
        amount=candidate.amount,
        currency=candidate.currency,
        source_document=anchor.source_document if anchor is not None else "",
        field_path=fact.key,
        excerpt=anchor.excerpt if anchor is not None else "",
        source_type=anchor.source_type if anchor is not None else "",
        requires_confirmation=fact.requires_confirmation,
        evidence_refs=tuple(item.to_provenance() for item in fact.anchors),
    )


def _money_candidate_from_text(
    value: str,
    *,
    fallback_currency: str,
) -> _MoneyCandidate | None:
    amount = _signed_decimal_from_text(value)
    if amount is None:
        return None
    currency = _currency_from_text(value) or normalize_monetary_currency(fallback_currency) or ""
    return _MoneyCandidate(amount=abs(amount), currency=currency)


def _money_candidate_from_supporting_text(
    value: str,
    *,
    fallback_currency: str,
) -> _MoneyCandidate | None:
    """Parse a charge amount without mistaking references or dates for money."""

    number_pattern = r"[-\u2212]?\s*\d(?:[\d\s.,]*\d)?"
    currency_pattern = r"(?:\b[A-Z]{3}\b|€|\$|£|\bEuro\b|\bUSDollars\b)"
    qualified: list[tuple[int, _MoneyCandidate]] = []
    for pattern in (
        rf"(?P<amount>{number_pattern})\s*(?P<currency>{currency_pattern})",
        rf"(?P<currency>{currency_pattern})\s*(?P<amount>{number_pattern})",
    ):
        for match in re.finditer(pattern, value, flags=re.IGNORECASE):
            candidate = _money_candidate_from_shared_parser(
                match.group(0),
                fallback_currency=fallback_currency,
            )
            if candidate is not None and candidate.currency:
                qualified.append((match.start(), candidate))
    labels = list(
        re.finditer(
            r"\b(?:amount|charge|cost|fee|freight|handling|insurance|premium|transport|total|value)\b",
            value,
            flags=re.IGNORECASE,
        )
    )
    for label in reversed(labels):
        qualified_after_label = [candidate for candidate in qualified if candidate[0] >= label.end()]
        if qualified_after_label:
            return min(
                qualified_after_label,
                key=lambda candidate: candidate[0],
            )[1]
        direct_amount = re.match(
            rf"\s*(?:[:=]\s*)?(?P<amount>{number_pattern})",
            value[label.end() :],
        )
        if direct_amount is not None:
            return _money_candidate_from_shared_parser(
                direct_amount.group("amount"),
                fallback_currency=fallback_currency,
            )

    if qualified:
        return max(qualified, key=lambda candidate: candidate[0])[1]

    numbers = list(re.finditer(number_pattern, value))
    if len(numbers) != 1:
        return None
    return _money_candidate_from_shared_parser(
        numbers[0].group(0),
        fallback_currency=fallback_currency,
    )


def _money_candidate_from_shared_parser(
    value: str,
    *,
    fallback_currency: str,
) -> _MoneyCandidate | None:
    """Adapt the shared locale-tolerant money parser to a ledger candidate."""

    parsed = parse_money_amount(value, default_currency=fallback_currency)
    if parsed is None:
        return None
    explicit_currency = _currency_from_text(value)
    return _MoneyCandidate(
        amount=parsed.amount,
        currency=(explicit_currency or parsed.currency or normalize_monetary_currency(fallback_currency) or ""),
    )


def _signed_decimal_from_text(value: str | None) -> Decimal | None:
    if not value:
        return None
    match = re.search(r"[-\u2212]?\s*\d[\d\s.,]*", value)
    if match is None:
        return None
    raw = match.group(0).replace("\u2212", "-").replace(" ", "")
    sign = Decimal("-1") if raw.startswith("-") else Decimal("1")
    raw = raw.lstrip("-")
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        raw = raw.replace(",", ".")
    try:
        return Decimal(raw) * sign
    except InvalidOperation:
        return None


def _currency_from_text(value: str | None) -> str | None:
    if not value:
        return None
    for token in re.findall(r"\b[A-Z]{3}\b|€|\$|£|\bEuro\b|\bUSDollars\b", value, flags=re.IGNORECASE):
        alias = {
            "euro": "EUR",
            "usdollars": "USD",
        }.get(token.casefold())
        if alias is not None:
            return alias
        normalized = normalize_monetary_currency(token)
        if normalized:
            return normalized
    return None


def _evidence_fact_text(fact: EvidenceFact) -> str:
    values = [str(fact.value)]
    values.extend(provenance.excerpt for provenance in fact.provenance if provenance.excerpt)
    return " ".join(value for value in values if value)


def _insurance_fact_is_insured_amount(candidate: _MoneyCandidate) -> bool:
    text = " ".join(
        part for part in (candidate.field_path, candidate.excerpt, candidate.source_type) if part
    ).casefold()
    if "premium" in text:
        return False
    return bool(
        re.search(
            r"\b(insured\s+(?:amount|value|sum)|sum\s+insured|policy\s+(?:amount|value))\b",
            text,
        )
        or candidate.source_type == DocumentType.INSURANCE_CERTIFICATE.value
    )


def _incoterm_price_includes_border_freight(
    incoterm: str | None,
    named_place: str | None,
) -> bool:
    from customs_assistant.valuation.incoterm_preprocessor import incoterm_cost_treatment

    return incoterm_cost_treatment(incoterm, named_place, "transport") == "included"


def _incoterm_price_includes_named_place_freight(incoterm: str | None) -> bool:
    """Return whether carriage to the named place is already in invoice price."""

    return (incoterm or "").upper() in {"CFR", "CPT", "CIF", "CIP", "DAP", "DPU", "DDP"}


def _incoterm_price_includes_border_insurance(
    incoterm: str | None,
    named_place: str | None,
) -> bool:
    code = (incoterm or "").upper()
    return code in {"CIF", "CIP"} and _named_place_is_eu(named_place)


def _incoterm_price_includes_named_place_insurance(incoterm: str | None) -> bool:
    """Return whether insurance to the named place is in the invoice price."""

    return (incoterm or "").upper() in {"CIF", "CIP"}


def _named_place_is_eu(named_place: str | None) -> bool:
    from customs_assistant.valuation.eu_locations import is_eu_location

    return is_eu_location(named_place or "")


def _format_decimal(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.01")), "f")


def _invoice_date_from_fact(fact: DeclarationFact | None) -> date | None:
    value = getattr(fact, "value", None)
    if isinstance(value, date):
        return value
    if isinstance(value, dict):
        parsed = value.get("parsed_date")
        if parsed:
            try:
                return date.fromisoformat(str(parsed))
            except ValueError:
                return None
        value = value.get("raw_date") or value.get("raw_value")
    if value is None:
        return None
    parsed_date = parse_trade_document_date(str(value))
    return parsed_date.parsed_date if parsed_date.is_reliable else None


def _fact_text(fact: DeclarationFact | None) -> str | None:
    value = getattr(fact, "value", None)
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("raw_value") or value.get("raw_date") or value.get("parsed_date") or value
    text = str(value).strip()
    return text or None


def _goods_transaction_currency(bundle: DocumentBundle) -> str:
    """Return the commercial-invoice currency used as the valuation base."""

    facts = bundle.declaration_facts
    selected = facts.currencies.transaction_currency
    candidates: list[DeclarationFact] = []
    if selected is not None:
        candidates.append(selected)
    candidates.extend(
        fact
        for fact in facts.alternatives
        if fact.key == "currency.transaction_currency"
    )
    records_by_filename = {
        record.filename: record for record in bundle.documents if record.filename
    }
    for fact in candidates:
        if _currency_fact_is_from_goods_invoice(fact, bundle, records_by_filename):
            text = _fact_text(fact)
            if text:
                return text
    return _fact_text(selected) or _first_line_currency(facts.goods.lines) or ""


def _currency_fact_is_from_goods_invoice(
    fact: DeclarationFact,
    bundle: DocumentBundle,
    records_by_filename: dict[str, object],
) -> bool:
    """Return whether a currency fact came from the primary goods invoice."""

    for anchor in fact.anchors or ():
        filename = str(getattr(anchor, "source_document", "") or "")
        if filename and filename == bundle.primary_goods_document:
            return True
        record = records_by_filename.get(filename)
        if record is None:
            source_type = str(getattr(anchor, "source_type", "") or "")
            if source_type == DocumentType.COMMERCIAL_INVOICE.value:
                return True
            continue
        if getattr(record, "role", None) == DocumentRole.PRIMARY_GOODS_INVOICE:
            return True
        if getattr(record, "document_type", None) == DocumentType.COMMERCIAL_INVOICE:
            return True
    return False


def _first_line_currency(lines: list[DeclarationGoodsLine]) -> str | None:
    for line in lines:
        currency = _fact_text(line.currency)
        if currency:
            return currency
    return None


def _incoterm_code(value: str | None) -> str | None:
    if not value:
        return None
    token = value.strip().split()[0].upper()
    return token[:3] if len(token) >= 3 else token


def _incoterm_named_place_from_text(value: str | None) -> str | None:
    if not value:
        return None
    parts = value.strip().split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else None


def _valuation_notes_from_bundle(bundle: DocumentBundle) -> list[str]:
    facts = bundle.declaration_facts
    notes: list[str] = []
    for conflict in [*bundle.conflicts, *facts.conflicts]:
        note = conflict.explanation.strip() if conflict.explanation else ""
        if not note:
            values = ", ".join(value for value in conflict.values if value)
            note = f"Conflict for {conflict.field_key}" + (f": {values}" if values else ".")
        if note:
            notes.append(note)
    for warning in facts.missing_source_warnings:
        note = warning.message.strip() or f"Missing source evidence for {warning.field_key}."
        if note:
            notes.append(note)
    for missing in bundle.missing_information:
        note = str(missing).strip()
        if note:
            notes.append(f"Missing document information: {note}.")
    return list(dict.fromkeys(notes))


def _line_input_from_normalized(
    line: NormalizedDeclarationLine,
    *,
    duty_treatment_country: str | None = None,
) -> DeclarationValuationLineInput:
    references = [
        f"{reference.source_document}:{reference.field_path}"
        for reference in line.document_references
        if reference.source_document or reference.field_path
    ]
    return DeclarationValuationLineInput(
        line_id=line.line_id,
        description=line.description,
        invoice_value=_decimal_from_text(line.value),
        currency=line.currency,
        quantity=Decimal(str(line.quantity)) if line.quantity is not None else None,
        unit=line.unit,
        taric_code=line.hs_code,
        origin_country=line.origin_country,
        duty_treatment_country=duty_treatment_country,
        source_references=references,
    )


def _decimal_from_text(value: str | None) -> Decimal:
    if not value:
        return Decimal("0")
    match = re.search(r"\d[\d\s.,]*", value)
    if match is None:
        return Decimal("0")
    raw = match.group(0).replace(" ", "")
    if "," in raw and "." in raw:
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        raw = raw.replace(",", ".")
    try:
        return Decimal(raw)
    except InvalidOperation:
        return Decimal("0")
