"""Batch adapters for declaration valuation worksheets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import TYPE_CHECKING

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationGoodsLine,
    DocumentBundle,
    DocumentType,
    SupportingDocumentEvidenceItem,
    SupportingEvidenceBucket,
)
from customs_assistant.batch.trade_dates import parse_trade_document_date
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
    from customs_assistant.core.models import EvidenceFact


def declaration_valuation_shipment_input_from_bundle(
    bundle: DocumentBundle,
    *,
    fallback_shipment_id: str,
    declaration_currency: str | None = None,
) -> DeclarationValuationShipmentInput:
    """Build shipment-level valuation input from declaration document facts.

    Args:
        bundle: Validated document bundle with declaration facts.
        fallback_shipment_id: Shipment identifier to use when the bundle has no ID.
        declaration_currency: Optional target declaration currency, e.g. BGN.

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
    incoterm_named_place = (
        _fact_text(facts.incoterms.named_place)
        or _incoterm_named_place_from_text(incoterm_text)
    )
    currency = (
        _fact_text(facts.currencies.transaction_currency)
        or _first_line_currency(facts.goods.lines)
        or ""
    )
    notes = _valuation_notes_from_bundle(bundle)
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
        currency=currency,
        incoterm=incoterm,
        incoterm_named_place=incoterm_named_place,
        freight_to_eu_border=freight.freight_to_eu_border,
        freight_internal_eu=freight.freight_internal_eu,
        freight_split_detected=freight.freight_split_detected,
        insurance_cost=insurance.insurance_cost,
        valuation_adjustments=adjustments,
        charge_decisions=charge_decisions,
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

    Returns:
        Declaration valuation worksheet input with bundle-level freight,
        insurance, credit-note, and declaration-currency evidence applied.
    """

    shipment = declaration_valuation_shipment_input_from_bundle(
        bundle,
        fallback_shipment_id=fallback_shipment_id,
        declaration_currency=declaration_currency,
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
    invoice = _money_candidate_from_declaration_fact(
        bundle.declaration_facts.invoice.goods_value
        or bundle.declaration_facts.invoice.total_amount,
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
                    (
                        "Use the primary commercial invoice price as the Article 70 "
                        "transaction-value starting point."
                    ),
                    invoice,
                ),
                legal_category="UCC Article 70(1)",
                review_required=(
                    invoice.requires_confirmation
                    or not bool(invoice.source_document)
                ),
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
                decision=(
                    "exclude"
                    if adjustment.reviewer_status == "applied"
                    else "review_required"
                ),
                reason=adjustment.reason,
                legal_category="UCC Article 70(1) price actually paid or payable",
                review_required=adjustment.reviewer_status != "applied",
            )
        )

    freight_candidates = _money_candidates(
        [
            *bundle.valuation_evidence.freight_amounts,
            *bundle.transport_evidence.freight_amounts,
        ],
        fallback_currency=(
            _fact_text(bundle.declaration_facts.currencies.freight_currency)
            or currency
        ),
    )
    for index, freight in enumerate(freight_candidates):
        decisions.append(
            _freight_charge_decision(
                freight,
                currency=currency,
                incoterm=incoterm,
                incoterm_named_place=incoterm_named_place,
                multiple=len(freight_candidates) > 1,
                consumed=index == 0,
            )
        )

    insurance_candidates = _money_candidates(
        bundle.valuation_evidence.insurance_amounts,
        fallback_currency=currency,
    )
    for index, insurance in enumerate(insurance_candidates):
        decisions.append(
            _insurance_charge_decision(
                insurance,
                currency=currency,
                incoterm=incoterm,
                incoterm_named_place=incoterm_named_place,
                multiple=len(insurance_candidates) > 1,
                consumed=index == 0,
            )
        )

    supporting_items = bundle.supporting_evidence_store.all_items()
    supporting_currencies = _supporting_source_currencies(supporting_items)
    for item in supporting_items:
        decision = _supporting_charge_decision(
            item,
            fallback_currency=(
                supporting_currencies.get(item.source_document) or currency
            ),
            transaction_currency=currency,
        )
        if decision is not None:
            decisions.append(decision)
    return decisions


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
) -> DeclarationValuationChargeDecision:
    """Build one source-backed freight treatment decision."""

    cif_included = _incoterm_price_includes_border_freight(
        incoterm,
        incoterm_named_place,
    )
    currency_conflict = bool(
        currency and freight.currency and freight.currency != currency
    )
    unconsumed = not cif_included and not consumed
    reason = _charge_evidence_reason(
        (
            "CIF/CIP/CFR/CPT price to the named EU place already includes "
            "border freight, so do not add it again."
            if cif_included
            else "Freight to the EU border is an Article 71 addition when not included in price."
        ),
        freight,
    )
    if unconsumed:
        reason = (
            f"{reason} This additional freight fact was not consumed by the "
            "deterministic valuation mapping; a reviewer must select or "
            "aggregate the applicable freight before use."
        )
    return DeclarationValuationChargeDecision(
        charge_id=_evidence_charge_id("freight-to-border", freight, multiple=multiple),
        section_key="cif_included_charges" if cif_included else "freight",
        label="Freight to the EU border",
        amount=freight.amount,
        currency=freight.currency or currency,
        source_document=freight.source_document or "source_not_recorded",
        source_field=freight.field_path or "valuation.freight_amount",
        decision=(
            "already_included"
            if cif_included
            else "review_required"
            if currency_conflict or unconsumed
            else "include"
        ),
        reason=reason,
        legal_category="UCC Article 71(1)(e)(i)",
        review_required=(
            freight.requires_confirmation
            or currency_conflict
            or unconsumed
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
) -> DeclarationValuationChargeDecision:
    """Build one source-backed insurance treatment decision."""

    cif_included = _incoterm_price_includes_border_insurance(
        incoterm,
        incoterm_named_place,
    )
    insured_value = _insurance_fact_is_insured_amount(insurance)
    currency_conflict = bool(
        currency and insurance.currency and insurance.currency != currency
    )
    unconsumed = not cif_included and not consumed
    reason = _charge_evidence_reason(
        (
            "CIF/CIP price to the named EU place already includes the insurance premium, so do not add it again."
            if cif_included and not insured_value
            else "Confirm that the source amount is an insurance premium rather than the insured goods value."
            if insured_value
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
        section_key="cif_included_charges" if cif_included else "insurance",
        label="Insurance to the EU border",
        amount=insurance.amount,
        currency=insurance.currency or currency,
        source_document=insurance.source_document or "source_not_recorded",
        source_field=insurance.field_path or "valuation.insurance_amount",
        decision=(
            "review_required"
            if insured_value or currency_conflict or unconsumed
            else "already_included"
            if cif_included
            else "include"
        ),
        reason=reason,
        legal_category="UCC Article 71(1)(e)(i)",
        review_required=(
            insured_value
            or insurance.requires_confirmation
            or currency_conflict
            or unconsumed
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
            candidate.source_document,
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
    """Return unambiguous currency facts keyed by supporting source document."""

    currencies: dict[str, set[str]] = {}
    for item in items:
        if not item.source_document or "currency" not in item.field_key.casefold():
            continue
        currency = _currency_from_text(str(item.value or "")) or _currency_from_text(
            item.excerpt
        )
        if currency:
            currencies.setdefault(item.source_document, set()).add(currency)
    return {
        source_document: next(iter(source_currencies))
        for source_document, source_currencies in currencies.items()
        if len(source_currencies) == 1
    }


def _supporting_charge_decision(
    item: SupportingDocumentEvidenceItem,
    *,
    fallback_currency: str,
    transaction_currency: str,
) -> DeclarationValuationChargeDecision | None:
    """Return an explicit non-goods decision for one supporting charge fact."""

    if item.kind != "declaration_fact":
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
        )
    ):
        section_key = "post_import_transport"
        label = "Post-import inland transport"
        legal_category = "UCC Article 72(a)"
        reason = (
            "Transport after entry into the Union customs territory is excluded "
            "from customs value."
        )
        review_required = item.requires_review
        charge_decision: ValuationChargeDecision = "exclude"
    elif any(
        token in normalized for token in ("inland transport", "inland_transport")
    ):
        section_key = "freight"
        label = "Inland transport with unconfirmed route"
        legal_category = "UCC Articles 71(1)(e) and 72(a) route review"
        reason = (
            "Confirm whether the inland leg occurred before or after entry into "
            "the Union customs territory before including or excluding it."
        )
        review_required = True
        charge_decision = "review_required"
    elif any(token in normalized for token in ("vat_only", "vat-only", "vat base")):
        section_key = "vat_only_charges"
        label = "VAT-base supporting charge"
        legal_category = "Import VAT base support (not Article 70 goods price)"
        reason = (
            "Retain the amount for VAT review without treating the service charge "
            "as commercial-invoice goods value."
        )
        review_required = item.requires_review
        charge_decision = "exclude"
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
        and any(
            token in normalized_field
            for token in ("amount", "charge", "cost", "fee", "total", "value")
        )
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
    else:
        return None

    value_text = str(item.value or "")
    money = _money_candidate_from_supporting_text(
        value_text,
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
        money = _money_candidate_from_supporting_text(
            item.excerpt,
            fallback_currency=fallback_currency,
        )
    if money is None:
        return None
    currency_conflict = bool(
        transaction_currency
        and money.currency
        and money.currency != transaction_currency
    )
    if currency_conflict:
        reason = (
            f"{reason} Source currency {money.currency} differs from transaction "
            f"currency {transaction_currency}; confirm the conversion basis."
        )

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
        review_required=(
            review_required or currency_conflict or not bool(item.source_document)
        ),
    )


def _supporting_charge_id(
    item: SupportingDocumentEvidenceItem,
    money: _MoneyCandidate,
) -> str:
    """Return an order-independent audit identifier for a supporting charge."""

    identity = "\x1f".join(
        (
            item.source_document,
            item.field_key,
            _format_decimal(money.amount),
            money.currency,
            item.excerpt,
            "\x1e".join(
                sorted(
                    "\x1d".join(
                        (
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
    freight = _first_money_candidate(
        [
            *bundle.valuation_evidence.freight_amounts,
            *bundle.transport_evidence.freight_amounts,
        ],
        fallback_currency=(
            _fact_text(bundle.declaration_facts.currencies.freight_currency)
            or currency
        ),
    )
    if freight is None:
        return _FreightMapping()

    if _incoterm_price_includes_border_freight(incoterm, incoterm_named_place):
        return _FreightMapping(
            notes=(
                f"freight_not_added_incoterm={incoterm}",
                (
                    f"freight_observed={_format_decimal(freight.amount)} "
                    f"{freight.currency}"
                ),
            )
        )
    if currency and freight.currency and freight.currency != currency:
        return _FreightMapping(
            notes=(
                (
                    "freight_currency_review_required="
                    f"{freight.currency}_vs_transaction_{currency}"
                ),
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
    insurance = _first_money_candidate(
        bundle.valuation_evidence.insurance_amounts,
        fallback_currency=currency,
    )
    if insurance is None:
        return _InsuranceMapping()
    if _insurance_fact_is_insured_amount(insurance):
        return _InsuranceMapping(
            notes=(
                (
                    "insurance_amount_treated_as_insured_value="
                    f"{_format_decimal(insurance.amount)} {insurance.currency}"
                ),
            )
        )
    if _incoterm_price_includes_border_insurance(incoterm, incoterm_named_place):
        return _InsuranceMapping(
            notes=(
                f"insurance_not_added_incoterm={incoterm}",
                (
                    f"insurance_premium_observed={_format_decimal(insurance.amount)} "
                    f"{insurance.currency}"
                ),
            )
        )
    if currency and insurance.currency and insurance.currency != currency:
        return _InsuranceMapping(
            notes=(
                (
                    "insurance_currency_review_required="
                    f"{insurance.currency}_vs_transaction_{currency}"
                ),
            )
        )
    return _InsuranceMapping(
        insurance_cost=insurance.amount,
        notes=(f"insurance_premium_mapped={_format_decimal(insurance.amount)} {insurance.currency}",),
    )


def _credit_note_adjustments_from_bundle(
    bundle: DocumentBundle,
    *,
    currency: str,
) -> list[DeclarationValuationAdjustment]:
    scope_documents = set(bundle.primary_invoice_scope_documents(include_adjustments=True))
    adjustments: list[DeclarationValuationAdjustment] = []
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
            anchor.source_document
            for fact in line.facts()
            for anchor in fact.anchors
            if anchor.source_document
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


def _first_money_candidate(
    facts: list[EvidenceFact],
    *,
    fallback_currency: str,
) -> _MoneyCandidate | None:
    candidates = _money_candidates(facts, fallback_currency=fallback_currency)
    return candidates[0] if candidates else None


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
            candidate.source_document,
            candidate.field_path,
            candidate.excerpt,
        )
        if key in seen:
            continue
        seen.add(key)
        candidates.append(candidate)
    return candidates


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
        qualified_after_label = [
            candidate
            for candidate in qualified
            if candidate[0] >= label.end()
        ]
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
        currency=(
            explicit_currency
            or parsed.currency
            or normalize_monetary_currency(fallback_currency)
            or ""
        ),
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
        part
        for part in (candidate.field_path, candidate.excerpt, candidate.source_type)
        if part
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
    code = (incoterm or "").upper()
    if code in {"CFR", "CPT"}:
        return True
    return code in {"CIF", "CIP"} and _named_place_is_eu(named_place)


def _incoterm_price_includes_border_insurance(
    incoterm: str | None,
    named_place: str | None,
) -> bool:
    code = (incoterm or "").upper()
    return code in {"CIF", "CIP"} and _named_place_is_eu(named_place)


def _named_place_is_eu(named_place: str | None) -> bool:
    text = (named_place or "").casefold()
    return any(
        token in text
        for token in (
            "varna",
            "burgas",
            "sofia",
            "bulgaria",
            "българия",
            "rotterdam",
            "hamburg",
            "piraeus",
        )
    )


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
