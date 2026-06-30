"""Structured filing-readiness aggregation for batch line items."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from customs_assistant.batch.models import (
    DomainReadiness,
    FilingReadiness,
    FilingReadinessStatus,
    ProcessedLineItem,
    RegulatoryReviewField,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from customs_assistant.core.models import DecisionFinality


_BLOCKING_FINALITIES: set[DecisionFinality] = {
    "requires_input",
    "requires_review",
    "blocked",
    "provisional",
}
_VALUATION_MISSING_KEYS = {
    "base_price",
    "commercial_invoice_value",
    "currency",
    "ddp_duty_rate",
    "ddp_price_includes_import_vat",
    "freight_internal_eu",
    "freight_to_eu_border",
    "import_vat_rate",
    "incoterm",
    "incoterm_named_place",
    "insurance_cost",
    "invoice_date",
    "method_d_data",
    "method_e_data",
    "related_party_justification",
    "shipment_incoterm_named_place",
}
_ORIGIN_STATUS_BLOCKERS = {
    "missing_evidence",
    "review_required",
    "unsupported_rule",
    "requires_input",
    "requires_review",
    "blocked",
    "error",
}
_UNSUPPORTED_PSR_MANUAL_REVIEW_KEY = "manual legal review of unsupported PSR text"
_UNSUPPORTED_PSR_OVERRIDE_FIELD_PATHS = {
    "origin.unsupported_psr_manual_legal_review",
}
_UNSUPPORTED_PSR_OVERRIDE_VALUES = {
    "manual_legal_review_complete",
}


def evaluate_batch_line_filing_readiness(item: ProcessedLineItem) -> FilingReadiness:
    """Evaluate strict declaration filing readiness for one batch line.

    Args:
        item: Processed batch line item.

    Returns:
        Structured aggregate readiness contract.

    Raises:
        None.
    """

    domains = [
        _classification_readiness(item),
        _origin_readiness(item),
        _valuation_readiness(item),
        _regulatory_readiness(item),
    ]
    blockers = [domain for domain in domains if domain.blocks_filing]
    declaration_ready = not blockers
    return FilingReadiness(
        status=(
            FilingReadinessStatus.FILING_READY
            if declaration_ready
            else FilingReadinessStatus.NOT_READY_FOR_FILING
        ),
        declaration_ready=declaration_ready,
        domains=domains,
        blockers=blockers,
        blocking_reasons=_dedupe(
            reason for domain in blockers for reason in domain.blocking_reasons
        ),
        required_evidence=_dedupe(
            evidence for domain in blockers for evidence in domain.required_evidence
        ),
        warnings=_dedupe(warning for domain in domains for warning in domain.warnings),
    )


def update_filing_readiness(item: ProcessedLineItem) -> ProcessedLineItem:
    """Attach current filing readiness to a batch line item.

    Args:
        item: Processed batch line item to update.

    Returns:
        The same line item with ``filing_readiness`` populated.

    Raises:
        None.
    """

    item.filing_readiness = evaluate_batch_line_filing_readiness(item)
    return item


def _classification_readiness(item: ProcessedLineItem) -> DomainReadiness:
    if item.missing_classification_confirmation():
        return DomainReadiness(
            domain="classification",
            finality="requires_review",
            field_key="classification.confirmation",
            blocking_reasons=[
                "Classification candidate confirmation is required before declaration filing."
            ],
            required_evidence=["classification_candidate_confirmation"],
            warnings=list(item.legal_notes),
            decision_id=item.classification_decision_id,
        )
    if not (item.taric_code or "").strip():
        return DomainReadiness(
            domain="classification",
            finality="requires_input",
            field_key="classification.code",
            blocking_reasons=["A declaration-ready line requires an approved TARIC code."],
            required_evidence=["taric_code"],
            warnings=list(item.legal_notes),
            decision_id=item.classification_decision_id,
        )
    if _semantic_bti_confirmation_missing(item):
        return DomainReadiness(
            domain="classification",
            finality="requires_review",
            field_key="classification.semantic_bti_confirmation",
            blocking_reasons=[
                "Semantic BTI evidence requires reviewer confirmation before declaration filing."
            ],
            required_evidence=["classification_semantic_bti_confirmation"],
            warnings=list(item.legal_notes),
            decision_id=item.classification_decision_id,
        )
    return DomainReadiness(
        domain="classification",
        finality="final",
        field_key="classification.confirmation",
        warnings=list(item.legal_notes),
        decision_id=item.classification_decision_id,
    )


def _origin_readiness(item: ProcessedLineItem) -> DomainReadiness:
    explicit_finality = _normalized_finality(getattr(item, "origin_finality", None))
    status = _normalized_text(getattr(item, "origin_status", None) or item.origin_flow_status)
    missing = _origin_missing_information(item)
    unsupported_psr_override_applied = (
        status == "unsupported_rule" and _origin_unsupported_psr_override_applied(item)
    )
    if unsupported_psr_override_applied:
        missing = [
            value for value in missing if not _is_unsupported_psr_manual_review_key(value)
        ]
    requires_review = (
        (item.origin_review_required and not unsupported_psr_override_applied)
        or item.requires_proof_review
        or (status in _ORIGIN_STATUS_BLOCKERS and not unsupported_psr_override_applied)
        or bool(missing)
        or explicit_finality in _BLOCKING_FINALITIES
    )
    finality: DecisionFinality = explicit_finality or ("requires_review" if requires_review else "final")

    if finality in _BLOCKING_FINALITIES or requires_review:
        reasons = list(missing)
        if status == "unsupported_rule" and not reasons and not unsupported_psr_override_applied:
            reasons.append("Manual legal review is required for unsupported origin rule text.")
        if (
            item.origin_review_required
            and not unsupported_psr_override_applied
            and "Origin evidence requires reviewer confirmation." not in reasons
        ):
            reasons.append("Origin evidence requires reviewer confirmation.")
        if item.requires_proof_review and "Proof of origin requires reviewer confirmation." not in reasons:
            reasons.append("Proof of origin requires reviewer confirmation.")
        if not reasons and finality != "final":
            reasons.append("Origin finality must be final before declaration filing.")
        return DomainReadiness(
            domain="origin",
            finality=finality,
            field_key="origin.finality",
            blocking_reasons=reasons,
            required_evidence=missing or ["origin_evidence"],
            warnings=list(item.origin_citations),
            decision_id=item.origin_decision_id,
        )

    return DomainReadiness(
        domain="origin",
        finality="final",
        field_key="origin.finality",
        warnings=list(item.origin_citations),
        decision_id=item.origin_decision_id,
    )


def _valuation_readiness(item: ProcessedLineItem) -> DomainReadiness:
    explicit_finality = _normalized_finality(getattr(item, "valuation_finality", None))
    worksheet = item.declaration_valuation_worksheet
    cascade_review = item.valuation_cascade_review
    missing = _valuation_missing_information(item)
    pending_assumptions = _pending_valuation_assumptions(item)
    blocking_reasons: list[str] = []
    required_evidence: list[str] = []

    if explicit_finality in _BLOCKING_FINALITIES:
        blocking_reasons.append("Valuation finality must be final before declaration filing.")
        required_evidence.extend(missing or ["valuation_finality"])
    if worksheet is not None and not bool(getattr(worksheet, "can_approve", False)):
        blocking_reasons.append("Valuation worksheet has blocking review actions.")
        required_evidence.append("valuation_worksheet_approval")
    if cascade_review is not None:
        cascade_blockers = list(getattr(cascade_review, "blocking_reasons", []) or [])
        blocking_reasons.extend(str(reason) for reason in cascade_blockers if str(reason).strip())
        if getattr(cascade_review, "review_required", False):
            required_evidence.append("valuation_cascade_review")
        fca_blockers = _fca_valuation_review_blockers(cascade_review, item)
        blocking_reasons.extend(fca_blockers)
        required_evidence.extend(
            "valuation_fca_freight_insurance_review" for _ in fca_blockers
        )
    if missing and explicit_finality != "final":
        blocking_reasons.extend(missing)
        required_evidence.extend(missing)
    if pending_assumptions:
        blocking_reasons.append(
            "Valuation assumptions require reviewer acknowledgement before declaration filing."
        )
        required_evidence.extend(pending_assumptions)

    if blocking_reasons or required_evidence:
        return DomainReadiness(
            domain="valuation",
            finality=explicit_finality or "requires_review",
            field_key="valuation.finality",
            blocking_reasons=_dedupe(blocking_reasons),
            required_evidence=_dedupe(required_evidence),
            warnings=_valuation_warnings(item),
            decision_id=item.valuation_decision_id,
        )

    return DomainReadiness(
        domain="valuation",
        finality=explicit_finality or "final",
        field_key="valuation.finality",
        warnings=_valuation_warnings(item),
        decision_id=item.valuation_decision_id,
    )


def _regulatory_readiness(item: ProcessedLineItem) -> DomainReadiness:
    missing_fields = item.missing_regulatory_review_fields()
    manual_signoff_missing = item.manual_signoff_required and not (
        item.regulatory_manual_signoff or item.manual_signoff_completed
    )
    if missing_fields or manual_signoff_missing:
        required = [field.value for field in missing_fields]
        if manual_signoff_missing and RegulatoryReviewField.MANUAL_SIGNOFF.value not in required:
            required.append(RegulatoryReviewField.MANUAL_SIGNOFF.value)
        return DomainReadiness(
            domain="regulatory",
            finality="requires_review",
            field_key="regulatory.review",
            blocking_reasons=[
                "TARIC regulatory review fields must be completed before declaration filing."
            ],
            required_evidence=required,
            warnings=list(item.regulatory_warnings),
            decision_id=None,
        )

    return DomainReadiness(
        domain="regulatory",
        finality="final",
        field_key="regulatory.review",
        warnings=list(item.regulatory_warnings),
        decision_id=None,
    )


def _origin_missing_information(item: ProcessedLineItem) -> list[str]:
    return [
        value
        for value in item.missing_information
        if _looks_origin_missing_key(value)
    ]


def _origin_unsupported_psr_override_applied(item: ProcessedLineItem) -> bool:
    for record in item.origin_override_records:
        field_path = _normalized_text(record.field_path)
        new_value = _normalized_text(record.new_value)
        reviewer_identity = _normalized_text(record.reviewer_identity)
        reason = str(record.reason or "").strip()
        if field_path not in _UNSUPPORTED_PSR_OVERRIDE_FIELD_PATHS:
            continue
        if record.scope != "item":
            continue
        if record.recalculation_status != "completed":
            continue
        if new_value not in _UNSUPPORTED_PSR_OVERRIDE_VALUES:
            continue
        if not reviewer_identity or reviewer_identity == "unknown":
            continue
        if not reason:
            continue
        return True
    return False


def _is_unsupported_psr_manual_review_key(value: str) -> bool:
    return _normalized_text(value) == _UNSUPPORTED_PSR_MANUAL_REVIEW_KEY


def _valuation_missing_information(item: ProcessedLineItem) -> list[str]:
    return [
        value
        for value in item.missing_information
        if _looks_valuation_missing_key(value)
    ]


def _valuation_warnings(item: ProcessedLineItem) -> list[str]:
    warnings: list[str] = []
    if item.duty_breakdown:
        warnings.append(item.duty_breakdown)
    return warnings


def _pending_valuation_assumptions(item: ProcessedLineItem) -> list[str]:
    required = set(getattr(item, "valuation_review_required_assumptions", []) or [])
    acknowledged = set(getattr(item, "valuation_assumption_acknowledgements", []) or [])
    return sorted(required - acknowledged)


def _fca_valuation_review_blockers(cascade_review: object, item: ProcessedLineItem) -> list[str]:
    """Return FCA freight/insurance blockers from a valuation cascade review."""

    incoterm_review = _object_get(cascade_review, "incoterm")
    incoterm = _normalized_text(
        _object_get(incoterm_review, "incoterm")
        or getattr(item, "incoterm", None)
    ).upper()
    if incoterm != "FCA":
        return []
    blockers: list[str] = []
    for adjustment in _object_get(cascade_review, "additions") or []:
        key = _normalized_text(_object_get(adjustment, "key"))
        status = _normalized_text(_object_get(adjustment, "status"))
        source_state = _normalized_text(_object_get(adjustment, "source_state"))
        label = str(_object_get(adjustment, "label") or key).strip()
        if key == "transport_to_border" and status in {"missing", "needs_review"}:
            blockers.append(f"{label} must be reviewed for FCA.")
        if key == "insurance" and source_state == "fallback_estimate":
            blockers.append(f"{label} fallback estimate must be reviewed for FCA.")
    return _dedupe(blockers)


def _object_get(value: object, key: str) -> object:
    """Read an attribute or dict value from model/dict review payloads."""

    if isinstance(value, dict):
        return value.get(key)
    return getattr(value, key, None)


def _semantic_bti_confirmation_missing(item: ProcessedLineItem) -> bool:
    tier = getattr(item, "classification_semantic_bti_tier", None)
    confirmed = bool(getattr(item, "classification_semantic_bti_confirmed", False))
    return str(tier) in {"strong_semantic", "warning_semantic"} and not confirmed


def _looks_origin_missing_key(value: str) -> bool:
    lowered = value.casefold()
    return any(
        token in lowered
        for token in (
            "origin",
            "proof",
            "psr",
            "bom",
            "supplier",
            "cumulation",
            "direct_transport",
            "transport",
            "manual legal review",
            "statement_on_origin",
        )
    )


def _looks_valuation_missing_key(value: str) -> bool:
    lowered = value.casefold()
    if lowered in _VALUATION_MISSING_KEYS:
        return True
    return any(
        token in lowered
        for token in (
            "valuation",
            "invoice",
            "currency",
            "freight",
            "incoterm",
            "insurance",
            "ddp",
            "method_d",
            "method_e",
            "related_party",
            "customs_value",
            "duty",
        )
    )


def _normalized_finality(value: object) -> DecisionFinality | None:
    text = _normalized_text(value)
    if text in {"final", "requires_input", "requires_review", "blocked", "provisional"}:
        return cast("DecisionFinality", text)
    return None


def _normalized_text(value: object) -> str:
    raw_value = getattr(value, "value", value)
    return str(raw_value or "").strip().casefold()


def _dedupe(values: Iterable[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
    return deduped
