"""Defensible batch audit-pack export with JSON, Markdown, and PDF bytes."""

from __future__ import annotations

import io
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, Field
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from customs_assistant.batch.decision_synthesis import BatchDecisionSynthesis  # noqa: TC001
from customs_assistant.batch.duty_treatment import EU_TR_CUSTOMS_UNION_ATR
from customs_assistant.batch.models import BatchJob, ProcessedLineItem  # noqa: TC001
from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.display import format_taric_display
from customs_assistant.core.money import normalize_monetary_currency
from customs_assistant.declaration.compliance import DeclarationComplianceProfile  # noqa: TC001
from customs_assistant.declaration.models import (
    DeclarationDraft,
    DeclarationLineDraft,
    DeclarationParty,
    DeclarationReadinessStatus,
    DeclarationValue,
    GoodsLineDraft,
)
from customs_assistant.valuation.models import ProvisionalValuation  # noqa: TC001

AUDIT_PACK_EXPORT_SCHEMA_VERSION = "CA-P2-036.audit_pack_export.v1"
AUDIT_PACK_RESPONSIBILITY_NOTICE = (
    "Audit export is a reviewer workpaper, not a customs filing. "
    "Human declarant or customs broker review remains required before submission."
)

_INCOMPLETE_VALUATION_METHOD_MARKERS = (
    "requires more information",
    "requires input",
    "requires review",
    "failed",
    "blocked",
    "incomplete",
)

_INCOMPLETE_VALUATION_FINALITY = (
    "requires_input",
    "requires_review",
    "blocked",
)


class AuditPackLineSummary(BaseModel):
    """Audit summary for one batch line.

    Args:
        line_number: Source line number.
        description: Goods description.
        selected_taric_code: Selected HS/CN/TARIC code.
        alternative_rejections: Candidate alternatives and rejection reasons.
        origin_summary: Origin result and evidence checklist.
        valuation_summary: Valuation cascade and calculation summary.
        valuation_status: Structured valuation export status.
        valuation_blocking_reasons: Reasons the customs value cannot be filed.
        provisional_valuation: Provisional valuation status, when applicable.
        citations: Legal and evidence citations.
        extracted_facts: Extracted document facts and provenance strings.
        warnings: Unresolved warnings.
        manual_confirmations: Manual confirmations captured for the line.
    """

    line_number: int
    description: str
    selected_taric_code: str | None = None
    alternative_rejections: tuple[str, ...] = Field(default_factory=tuple)
    origin_summary: tuple[str, ...] = Field(default_factory=tuple)
    valuation_summary: tuple[str, ...] = Field(default_factory=tuple)
    valuation_status: str = "not_assessed"
    valuation_blocking_reasons: tuple[str, ...] = Field(default_factory=tuple)
    provisional_valuation: ProvisionalValuation | None = None
    citations: tuple[str, ...] = Field(default_factory=tuple)
    extracted_facts: tuple[str, ...] = Field(default_factory=tuple)
    warnings: tuple[str, ...] = Field(default_factory=tuple)
    manual_confirmations: tuple[str, ...] = Field(default_factory=tuple)


class AuditPackExport(BaseModel):
    """One-click audit-pack export for a batch.

    Args:
        schema_version: Stable audit-pack export schema.
        batch_id: Batch identifier.
        generated_at: UTC generation timestamp.
        filing_readiness: Filing readiness carried from declaration draft.
        export_target: Chosen first declaration export target label.
        line_summaries: Per-line audit summaries.
        unresolved_warnings: Batch-level unresolved warnings and blockers.
        corpus_versions: TARIC/agreement/model corpus versions surfaced by lines.
        decision_synthesis: Optional broker-style decision synthesis included
            in the audit JSON and Markdown when available.
        markdown: Reviewer-facing Markdown audit pack.
        responsibility_notice: Human responsibility notice included in exports.
        json_text: Machine-readable JSON export.
        pdf_bytes: PDF audit pack bytes.
    """

    schema_version: str = AUDIT_PACK_EXPORT_SCHEMA_VERSION
    batch_id: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC).replace(microsecond=0))
    filing_readiness: DeclarationReadinessStatus = DeclarationReadinessStatus.NOT_READY_FOR_FILING
    export_target: str = "Generic EUCDM/SAD audit-pack structured export"
    declaration_draft: DeclarationDraft | None = None
    line_summaries: tuple[AuditPackLineSummary, ...] = Field(default_factory=tuple)
    unresolved_warnings: tuple[str, ...] = Field(default_factory=tuple)
    corpus_versions: tuple[str, ...] = Field(default_factory=tuple)
    decision_synthesis: BatchDecisionSynthesis | None = None
    markdown: str
    responsibility_notice: str = AUDIT_PACK_RESPONSIBILITY_NOTICE
    json_text: str
    pdf_bytes: bytes


def build_batch_audit_pack_export(
    *,
    batch: BatchJob,
    declaration_draft: DeclarationDraft | None = None,
    compliance_profiles: list[DeclarationComplianceProfile] | None = None,
    decision_synthesis: BatchDecisionSynthesis | None = None,
    generated_at: datetime | None = None,
) -> AuditPackExport:
    """Build a one-click audit pack for one batch.

    Args:
        batch: Batch job with processed items.
        declaration_draft: Optional declaration draft carrying filing readiness.
        compliance_profiles: Optional compliance profiles by line.
        decision_synthesis: Optional broker-style synthesis to embed in the
            audit pack.
        generated_at: Optional deterministic generation timestamp.

    Returns:
        Audit pack export with JSON, Markdown, and PDF bytes.
    """

    timestamp = generated_at or datetime.now(UTC).replace(microsecond=0)
    profile_by_line = {profile.line_id: profile for profile in compliance_profiles or []}
    draft = declaration_draft or build_declaration_draft_from_batch(
        batch=batch,
        compliance_profiles=compliance_profiles or [],
    )
    line_summaries = tuple(
        _line_summary(item, profile_by_line.get(f"decl-line-{item.line_number:03d}"))
        for item in batch.items
    )
    readiness = draft.readiness_status
    export_target = draft.export_target.label
    unresolved = _unresolved_warnings(line_summaries, draft)
    corpus_versions = _corpus_versions(batch.items)
    markdown = _markdown(
        batch_id=batch.job_id,
        generated_at=timestamp,
        filing_readiness=readiness,
        export_target=export_target,
        declaration_draft=draft,
        line_summaries=line_summaries,
        unresolved_warnings=unresolved,
        corpus_versions=corpus_versions,
        decision_synthesis=decision_synthesis,
    )
    export = AuditPackExport(
        batch_id=batch.job_id,
        generated_at=timestamp,
        filing_readiness=readiness,
        export_target=export_target,
        declaration_draft=draft,
        line_summaries=line_summaries,
        unresolved_warnings=unresolved,
        corpus_versions=corpus_versions,
        decision_synthesis=decision_synthesis,
        markdown=markdown,
        json_text="",
        pdf_bytes=b"",
    )
    json_text = export.model_copy(update={"json_text": "", "pdf_bytes": b""}).model_dump_json(
        indent=2,
        exclude={"markdown", "json_text", "pdf_bytes"},
    )
    pdf_bytes = _pdf_bytes(markdown)
    return export.model_copy(update={"json_text": json_text, "pdf_bytes": pdf_bytes})


def build_declaration_draft_from_batch(
    *,
    batch: BatchJob,
    compliance_profiles: list[DeclarationComplianceProfile] | None = None,
) -> DeclarationDraft:
    """Build a generic EUCDM/SAD draft from batch line results.

    Args:
        batch: Batch job to convert into declaration draft lines.
        compliance_profiles: Optional compliance profiles keyed by declaration
            line ID.

    Returns:
        Draft with known line fields filled and mandatory filing fields marked
        missing until confirmed.
    """

    profile_by_line = {profile.line_id: profile for profile in compliance_profiles or []}
    lines: list[DeclarationLineDraft] = []
    for item in batch.items:
        line_id = f"decl-line-{item.line_number:03d}"
        profile = profile_by_line.get(line_id)
        customs_value_eur = _customs_value_eur_or_none(item)
        valuation_status = _valuation_status(item, customs_value_eur)
        valuation_blocking_reasons = tuple(_valuation_blocking_reasons(item))
        lines.append(
            DeclarationLineDraft(
                goods=GoodsLineDraft(
                    line_id=line_id,
                    description=item.description,
                    commodity_code=item.taric_code,
                    quantity=Decimal(str(item.quantity)) if item.quantity is not None else None,
                    unit=item.unit,
                    origin_country=item.origin_country,
                    value=DeclarationValue(
                        amount=Decimal(str(item.invoice_value)) if item.invoice_value is not None else None,
                        currency=_monetary_currency_or_none(item.currency),
                        customs_value_eur=customs_value_eur,
                        valuation_status=valuation_status,
                        valuation_blocking_reasons=valuation_blocking_reasons,
                        source_refs=tuple(item.declaration_evidence_ids),
                    ),
                    source_refs=tuple(item.declaration_evidence_ids),
                ),
                procedure=profile.procedure_code if profile is not None else None,
                document_codes=profile.document_codes if profile is not None else (),
                box44_additional_information=(
                    profile.additional_information if profile is not None else ()
                ),
                screenings=profile.screenings if profile is not None else (),
                vat_excise=profile.vat_excise if profile is not None else None,
                manual_confirmations=tuple(
                    value
                    for value in (
                        "classification_candidate"
                        if item.classification_candidate_confirmed
                        else "",
                        "regulatory_signoff"
                        if item.regulatory_manual_signoff or item.manual_signoff_completed
                        else "",
                    )
                    if value
                ),
            )
        )
    return DeclarationDraft(
        declaration_id=batch.job_id,
        parties=_declaration_parties_from_batch(batch),
        lines=tuple(lines),
        notes=("Generated from batch results; missing fields remain broker-review blockers.",),
    )


def _declaration_parties_from_batch(batch: BatchJob) -> tuple[DeclarationParty, ...]:
    """Return declaration party candidates extracted from document facts."""

    parties_by_role = {
        party.role.value: party
        for party in _document_bundle_declaration_parties(batch.document_bundle)
    }
    for role in ("importer", "exporter", "declarant"):
        parties_by_role.setdefault(role, DeclarationParty(role=role))
    ordered_roles = ("importer", "exporter", "declarant", "representative")
    return tuple(
        parties_by_role[role]
        for role in ordered_roles
        if role in parties_by_role
    )


def _document_bundle_declaration_parties(document_bundle: object | None) -> list[DeclarationParty]:
    """Return party candidates from a document intelligence bundle."""

    if document_bundle is None:
        return []
    facts = getattr(getattr(document_bundle, "declaration_facts", None), "parties", None)
    if facts is None:
        return []
    candidates: list[DeclarationParty] = []
    for role in ("importer", "exporter", "declarant", "representative"):
        fact = getattr(facts, role, None)
        if fact is None:
            continue
        candidates.append(_declaration_party_from_fact(role, fact))
    return candidates


def _declaration_party_from_fact(role: str, fact: object) -> DeclarationParty:
    """Build an unconfirmed declaration party candidate from a fact."""

    value = getattr(fact, "value", None)
    if isinstance(value, dict):
        name = _text_or_none(value.get("name"))
        address = _text_or_none(value.get("address"))
        country = _party_country(value.get("country"), address)
        identifier = _text_or_none(value.get("identifier"))
        raw_identifier = _text_or_none(value.get("raw_identifier")) or identifier
    else:
        name = _text_or_none(value)
        address = None
        country = None
        identifier = None
        raw_identifier = None
    return DeclarationParty(
        role=role,
        name=name,
        eori=_eori_or_none(identifier),
        tin=identifier,
        raw_identifier=raw_identifier,
        country=country,
        address=address,
        source_refs=_fact_source_refs(fact),
        confirmed=False,
    )


def _party_country(value: object | None, address: str | None) -> str | None:
    """Return a normalized country code from party data."""

    text = _text_or_none(value)
    if text:
        normalized = normalize_country_code(text)
        if normalized:
            return normalized
    if not address:
        return None
    if "държава" in address.casefold() or "country" in address.casefold():
        return None
    match = re.match(r"\s*([A-Z]{2})\b", address, re.IGNORECASE)
    return normalize_country_code(match.group(1)) if match else None


def _eori_or_none(value: str | None) -> str | None:
    """Return an EORI-like identifier without strict validation."""

    if value is None:
        return None
    normalized = re.sub(r"\s+", "", value).upper()
    if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3,}", normalized):
        return normalized
    return None


def _fact_source_refs(fact: object) -> tuple[str, ...]:
    """Return compact source references for a declaration fact."""

    refs: list[str] = []
    for anchor in getattr(fact, "anchors", []) or []:
        parts = [
            getattr(anchor, "source_document", ""),
            getattr(anchor, "field_path", ""),
        ]
        line_number = getattr(anchor, "line_number", None)
        if line_number is not None:
            parts.append(f"line {line_number}")
        refs.append(" ".join(part for part in parts if part))
    return tuple(_dedupe(refs))


def _text_or_none(value: object | None) -> str | None:
    """Return stripped text or None."""

    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _monetary_currency_or_none(value: str | None) -> str | None:
    """Return an ISO-like currency code unless the token is a mass/unit code."""

    return normalize_monetary_currency(value)


def _customs_value_eur_or_none(item: ProcessedLineItem) -> Decimal | None:
    """Return customs value only when it is final enough for filing export."""

    if item.customs_value is None:
        return None
    value = _decimal_or_none(item.customs_value)
    if value is None:
        return None
    if _valuation_requires_more_information(item):
        return None
    return value


def _line_summary(
    item: ProcessedLineItem,
    compliance_profile: DeclarationComplianceProfile | None,
) -> AuditPackLineSummary:
    alternatives = tuple(
        f"{alternative.code}: {alternative.description} - rejected because {alternative.reason_rejected}"
        for alternative in item.alternatives
    )
    origin_summary = tuple(
        _dedupe(
            [
                f"Origin country: {item.origin_country}" if item.origin_country else "",
                f"Preference eligible: {item.preference_eligible}" if item.preference_eligible is not None else "",
                f"Agreement: {item.preference_agreement}" if item.preference_agreement else "",
                f"Origin rule: {item.origin_rule}" if item.origin_rule else "",
                *_origin_evidence_summary_lines(item.origin_evidence),
                *_origin_attachment_summary_lines(item),
                _origin_acknowledgement_summary_line(item),
                *[f"Missing: {value}" for value in item.missing_information],
            ]
        )
    )
    customs_value_eur = _customs_value_eur_or_none(item)
    valuation_status = _valuation_status(item, customs_value_eur)
    valuation_blocking_reasons = tuple(_valuation_blocking_reasons(item))
    valuation_summary = tuple(
        _dedupe(
            [
                f"Invoice value: {_money(item.invoice_value)} {item.currency}" if item.invoice_value is not None else "",
                _customs_value_summary_line(customs_value_eur, valuation_status),
                f"Duty rate: {_money(item.duty_rate)}%" if item.duty_rate is not None else "",
                f"Duty amount: {_money(item.duty_amount)} EUR" if item.duty_amount is not None else "",
                f"Duty treatment: {_duty_treatment_label(item)}" if _duty_treatment_label(item) else "",
                (
                    f"Duty amount override: {_money(item.duty_amount_override)} EUR"
                    if item.duty_amount_override is not None
                    else ""
                ),
                f"Valuation method: {item.valuation_method_used}" if item.valuation_method_used else "",
                item.duty_breakdown or "",
            ]
        )
    )
    warnings = list(item.regulatory_warnings)
    if item.clarification_needed:
        warnings.append(item.clarification_needed)
    warnings.extend(f"Valuation blocker: {reason}" for reason in valuation_blocking_reasons)
    if compliance_profile is not None:
        warnings.extend(compliance_profile.blocking_reasons())
    citations = _dedupe(
        [
            *item.legal_notes,
            *item.origin_citations,
            *item.regulatory_citations,
            *[ruling.case_number for ruling in item.ecj_rulings],
        ]
    )
    extracted_facts = _dedupe(
        [
            *item.declaration_evidence_ids,
            *item.declaration_source_types,
            *item.declaration_lineage_json,
        ]
    )
    confirmations = _dedupe(
        [
            "Classification candidate confirmed" if item.classification_candidate_confirmed else "",
            "Regulatory manual signoff" if item.regulatory_manual_signoff or item.manual_signoff_completed else "",
            "Duty amount override applied" if item.duty_amount_override is not None else "",
            "Physical proof of origin acknowledged by reviewer"
            if item.origin_proof_acknowledgement is not None
            and item.origin_proof_acknowledgement.filing_ready_override
            else "",
            "Batch item approved" if item.approved else "",
        ]
    )
    return AuditPackLineSummary(
        line_number=item.line_number,
        description=item.description,
        selected_taric_code=item.taric_code,
        alternative_rejections=alternatives,
        origin_summary=origin_summary,
        valuation_summary=valuation_summary,
        valuation_status=valuation_status,
        valuation_blocking_reasons=valuation_blocking_reasons,
        provisional_valuation=item.provisional_valuation,
        citations=tuple(citations),
        extracted_facts=tuple(extracted_facts),
        warnings=tuple(_dedupe(warnings)),
        manual_confirmations=tuple(confirmations),
    )


def _customs_value_summary_line(customs_value_eur: Decimal | None, valuation_status: str) -> str:
    """Return the audit-facing customs-value line."""

    if customs_value_eur is not None:
        return f"Customs value: {_money(customs_value_eur)} EUR"
    if valuation_status == "provisional":
        return "Customs value: provisional - reviewer confirmation required"
    if valuation_status == "requires_more_information":
        return "Customs value: not calculated - requires more information"
    return ""


def _valuation_status(item: ProcessedLineItem, customs_value_eur: Decimal | None) -> str:
    """Return structured valuation status for audit JSON."""

    if item.provisional_valuation is not None:
        return "provisional"
    if _valuation_requires_more_information(item):
        return "requires_more_information"
    if customs_value_eur is not None:
        return "calculated"
    return "not_assessed"


def _valuation_requires_more_information(item: ProcessedLineItem) -> bool:
    """Return whether valuation data is incomplete for filing export."""

    method = (item.valuation_method_used or "").casefold()
    if any(marker in method for marker in _INCOMPLETE_VALUATION_METHOD_MARKERS):
        return True
    if str(item.status) == "requires_input":
        return True
    if item.valuation_review_required_assumptions:
        return True
    cascade_review = item.valuation_cascade_review
    if cascade_review is not None and (
        cascade_review.blocking_reasons or cascade_review.review_required
    ):
        return True
    worksheet = item.declaration_valuation_worksheet
    if worksheet is not None:
        if not bool(getattr(worksheet, "can_approve", False)):
            return True
        result = getattr(worksheet, "valuation_result", None)
        finality = str(getattr(result, "finality", "") or "")
        if finality in _INCOMPLETE_VALUATION_FINALITY:
            return True
        if bool(getattr(result, "review_required", False)):
            return True
        if getattr(result, "missing_information", []) or getattr(result, "calculation_blockers", []):
            return True
    value = _decimal_or_none(item.customs_value)
    invoice_value = _decimal_or_none(item.invoice_value)
    return value == 0 and invoice_value is not None and invoice_value > 0 and not method


def _valuation_blocking_reasons(item: ProcessedLineItem) -> list[str]:
    """Return filing blockers for incomplete valuation state."""

    if not _valuation_requires_more_information(item):
        return []
    reasons: list[str] = []
    reasons.extend(item.valuation_review_required_assumptions)
    cascade_review = item.valuation_cascade_review
    if cascade_review is not None:
        reasons.extend(cascade_review.blocking_reasons)
    worksheet = item.declaration_valuation_worksheet
    if worksheet is not None:
        result = getattr(worksheet, "valuation_result", None)
        reasons.extend(str(value) for value in getattr(result, "missing_information", []) or [])
        reasons.extend(str(value) for value in getattr(result, "calculation_blockers", []) or [])
        fallback_reason = getattr(result, "fallback_reason", None)
        if fallback_reason:
            reasons.append(str(fallback_reason))
        for action in getattr(worksheet, "review_actions", []) or []:
            if bool(getattr(action, "blocking", False)):
                reason = str(getattr(action, "reason", "") or "")
                if reason:
                    reasons.append(reason)
                field_path = str(getattr(action, "field_path", "") or "")
                if field_path:
                    reasons.append(field_path)
    if not reasons:
        reasons.append("freight_to_eu_border")
        if normalize_monetary_currency(item.currency) != "EUR":
            reasons.append("exchange_rate_or_allocation_unconfirmed")
    return _dedupe(reasons)


def _decimal_or_none(value: float | Decimal | None) -> Decimal | None:
    """Return a Decimal value or None when the source is not numeric."""

    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _duty_treatment_label(item: ProcessedLineItem) -> str:
    """Return the audit-facing duty-treatment label for a batch line."""

    treatment = item.duty_treatment_result
    basis = item.duty_treatment_basis or (treatment.treatment_basis if treatment else "")
    route = treatment.route if treatment else ""
    if basis == EU_TR_CUSTOMS_UNION_ATR or route == "customs_union":
        return "EU-Turkiye customs union (A.TR movement evidence): 0% duty"
    if treatment is not None and treatment.treatment_name:
        if item.duty_rate is not None:
            return f"{treatment.treatment_name}: {_money(item.duty_rate)}% duty"
        return treatment.treatment_name
    return ""


def _origin_acknowledgement_summary_line(item: ProcessedLineItem) -> str:
    """Return a broker-handoff summary for physical proof acknowledgement."""

    acknowledgement = item.origin_proof_acknowledgement
    if acknowledgement is None:
        return ""
    return (
        "Physical proof acknowledged by reviewer; "
        f"id={acknowledgement.acknowledgement_id}; "
        f"country={acknowledgement.origin_country or ''}; "
        "not digitally validated; reviewer accepted filing responsibility."
    )


def _origin_attachment_summary_lines(item: ProcessedLineItem) -> list[str]:
    """Return broker-handoff summaries for supplemental Origin attachments."""

    lines: list[str] = []
    for attachment in item.origin_evidence_attachments:
        category = _origin_evidence_category(
            " ".join(
                [
                    attachment.filename,
                    attachment.proof_type or "",
                    *attachment.summary_lines,
                    attachment.source_text_excerpt,
                ]
            )
        )
        parts = [
            f"{category}: attachment {attachment.filename}",
            f"status={attachment.extraction_status}",
            f"sha256={attachment.sha256}",
        ]
        if attachment.extracted_origin_country:
            parts.append(f"extracted_origin={attachment.extracted_origin_country}")
        if attachment.proof_type:
            parts.append(f"proof_type={attachment.proof_type}")
        lines.append("; ".join(parts))
    return lines


def _origin_evidence_summary_lines(values: list[str]) -> list[str]:
    """Return categorized origin evidence summary lines."""

    return [
        f"{_origin_evidence_category(value)}: {value}"
        for value in values
        if value
    ]


def _origin_evidence_category(value: str) -> str:
    """Return the audit-pack category for an origin-adjacent evidence line."""

    text = value.casefold()
    if re.search(r"\bA\.?\s*T\.?\s*R\.?\b", value, re.IGNORECASE) or any(
        marker in text
        for marker in (
            "free-circulation",
            "free circulation",
            "movement certificate",
            "customs union",
        )
    ):
        return "Movement evidence"
    if any(
        marker in text
        for marker in (
            "cmr",
            "carrier",
            "transport",
            "route",
            "dispatch",
            "destination",
            "delivery",
        )
    ):
        return "Transport evidence"
    if any(
        marker in text
        for marker in (
            "packing",
            "package",
            "pallet",
            "carton",
            "gross weight",
            "net weight",
        )
    ):
        return "Packing evidence"
    if any(
        marker in text
        for marker in (
            "certificate of origin",
            "statement on origin",
            "origin declaration",
            "country of origin",
            "origin country",
            "claimed origin",
        )
    ):
        return "Product origin evidence"
    return "Review evidence"


def _unresolved_warnings(
    lines: tuple[AuditPackLineSummary, ...],
    declaration_draft: DeclarationDraft | None,
) -> tuple[str, ...]:
    warnings = [warning for line in lines for warning in line.warnings]
    if declaration_draft is not None:
        warnings.extend(finding.reason for finding in declaration_draft.readiness_findings if finding.blocking)
    if declaration_draft is None:
        warnings.append("Declaration draft not supplied; audit pack is not ready for filing.")
    return tuple(_dedupe(warnings))


def _corpus_versions(items: list[ProcessedLineItem]) -> tuple[str, ...]:
    values: list[str] = []
    for item in items:
        values.extend(
            [
                f"classification TARIC {item.classification_taric_version}" if item.classification_taric_version else "",
                f"origin agreement {item.origin_agreement_version}" if item.origin_agreement_version else "",
                f"valuation TARIC {item.valuation_taric_version}" if item.valuation_taric_version else "",
            ]
        )
    return tuple(_dedupe(values))


def _markdown(
    *,
    batch_id: str,
    generated_at: datetime,
    filing_readiness: DeclarationReadinessStatus,
    export_target: str,
    declaration_draft: DeclarationDraft,
    line_summaries: tuple[AuditPackLineSummary, ...],
    unresolved_warnings: tuple[str, ...],
    corpus_versions: tuple[str, ...],
    decision_synthesis: BatchDecisionSynthesis | None,
) -> str:
    lines = [
        f"# Audit Pack: {batch_id}",
        "",
        f"Generated: {generated_at.isoformat()}",
        f"Export target: {export_target}",
        f"Filing readiness: {filing_readiness.value}",
        f"Responsibility: {AUDIT_PACK_RESPONSIBILITY_NOTICE}",
        "",
        "## Unresolved Warnings",
        *(_bullet_list(unresolved_warnings) or ["- None"]),
        "",
        "## Corpus Versions",
        *(_bullet_list(corpus_versions) or ["- Not surfaced"]),
        "",
        "## Declaration Draft Completeness",
        "- Filing-ready status is blocked until mandatory parties, procedure codes, document codes, and reviewer confirmations are complete.",
        "",
        "## Declaration Parties",
        *(_party_markdown_lines(declaration_draft.parties) or ["- Not surfaced"]),
    ]
    for summary in line_summaries:
        lines.extend(
            [
                "",
                f"## Line {summary.line_number}: {summary.description}",
                f"- Selected HS/TARIC code: {format_taric_display(summary.selected_taric_code) or 'missing'}",
                "- Candidate alternatives and rejection reasons:",
                *(
                    _bullet_list(
                        tuple(
                            _format_taric_prefixed_text(rejection)
                            for rejection in summary.alternative_rejections
                        ),
                        indent=True,
                    )
                    or ["  - None surfaced"]
                ),
                "- Origin result and evidence checklist:",
                *(_bullet_list(summary.origin_summary, indent=True) or ["  - Not assessed"]),
                "- Valuation cascade and calculations:",
                *(_bullet_list(summary.valuation_summary, indent=True) or ["  - Not assessed"]),
            ]
        )
        if summary.provisional_valuation is not None:
            lines.extend(
                [
                    "- Provisional valuation:",
                    f"  - Reason: {summary.provisional_valuation.reason}",
                    f"  - Follow-up date: {summary.provisional_valuation.follow_up_date}",
                    f"  - Guarantee required: {summary.provisional_valuation.guarantee_required}",
                ]
            )
        lines.extend(
            [
                "- Citations and legal weight:",
                *(_bullet_list(summary.citations, indent=True) or ["  - None surfaced"]),
                "- Extracted document facts with provenance:",
                *(_bullet_list(summary.extracted_facts, indent=True) or ["  - None surfaced"]),
                "- Manual confirmations:",
                *(_bullet_list(summary.manual_confirmations, indent=True) or ["  - None recorded"]),
            ]
        )
    if decision_synthesis is not None:
        lines.extend(_decision_synthesis_markdown(decision_synthesis))
    return "\n".join(lines) + "\n"


def _party_markdown_lines(parties: tuple[DeclarationParty, ...]) -> list[str]:
    """Return markdown lines for declaration party candidates."""

    lines: list[str] = []
    for party in parties:
        values = [
            party.name or "not surfaced",
            f"country={party.country}" if party.country else "",
            f"id={party.tin or party.eori}" if party.tin or party.eori else "",
            f"address={party.address}" if party.address else "",
            "confirmed" if party.confirmed else "unconfirmed",
        ]
        label = party.role.value.replace("_", " ").title()
        lines.append(f"- {label}: {'; '.join(value for value in values if value)}")
    return lines


def _decision_synthesis_markdown(synthesis: BatchDecisionSynthesis) -> list[str]:
    """Return reviewer-facing Markdown lines for the batch synthesis."""

    lines = [
        "",
        "## Batch Decision Synthesis",
        f"- Shipment summary: {synthesis.shipment_summary or 'Not surfaced'}",
    ]
    if synthesis.remaining_blockers:
        lines.extend(
            [
                "- Remaining blockers:",
                *_bullet_list(tuple(synthesis.remaining_blockers), indent=True),
            ]
        )
    if synthesis.warnings:
        lines.extend(
            [
                "- Warnings:",
                *_bullet_list(tuple(synthesis.warnings), indent=True),
            ]
        )
    for line in synthesis.line_summaries:
        lines.extend(
            [
                "",
                f"### Decision Synthesis Line {line.line_id}",
                f"- Product identity: {line.product_identity_summary or 'Not surfaced'}",
                f"- Selected TARIC: {format_taric_display(line.selected_taric_code) or 'missing'}",
                f"- Classification reasoning: {line.classification_reasoning or 'Not surfaced'}",
                "- Rejected alternatives:",
                *(
                    _bullet_list(
                        tuple(
                            (
                                f"{format_taric_display(alternative.code) or alternative.code}: "
                                f"{alternative.reason or alternative.description or 'No reason surfaced'}"
                            )
                            for alternative in line.rejected_alternatives
                        ),
                        indent=True,
                    )
                    or ["  - None surfaced"]
                ),
                f"- Origin: {line.origin_summary or 'Not assessed'}",
                f"- Valuation: {line.valuation_summary or 'Not assessed'}",
                "- Evidence table:",
                *(
                    _bullet_list(
                        tuple(_evidence_entry_markdown(entry) for entry in line.evidence_table),
                        indent=True,
                    )
                    or ["  - None surfaced"]
                ),
            ]
        )
    return lines


def _evidence_entry_markdown(entry: object) -> str:
    """Return compact Markdown for one synthesis evidence table entry."""

    domain = str(getattr(entry, "domain", "") or "").strip()
    fact_key = str(getattr(entry, "fact_key", "") or "").strip()
    value = str(getattr(entry, "value", "") or "").strip()
    source = str(getattr(entry, "source_document", "") or "").strip()
    note = str(getattr(entry, "note", "") or "").strip()
    used = "used" if bool(getattr(entry, "used_for_decision", False)) else "retained"
    parts = [
        f"{domain}/{fact_key}".strip("/"),
        value,
        f"source={source}" if source else "",
        used,
        note,
    ]
    return " - ".join(part for part in parts if part)


def _pdf_bytes(markdown: str) -> bytes:
    output = io.BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, title="Customs Audit Pack")
    styles = getSampleStyleSheet()
    story: list[object] = []
    for line in markdown.splitlines():
        if line.startswith("# "):
            story.append(Paragraph(line[2:], styles["Title"]))
        elif line.startswith("## "):
            story.append(Spacer(1, 8))
            story.append(Paragraph(line[3:], styles["Heading2"]))
        elif line.startswith("- ") or line.startswith("  - "):
            story.append(Paragraph(line.replace("  - ", "- "), styles["BodyText"]))
        elif line.strip():
            story.append(Paragraph(line, styles["BodyText"]))
        else:
            story.append(Spacer(1, 6))
    doc.build(story)
    return output.getvalue()


def _bullet_list(values: tuple[str, ...], *, indent: bool = False) -> list[str]:
    prefix = "  - " if indent else "- "
    return [f"{prefix}{value}" for value in values if value]


def _format_taric_prefixed_text(value: str) -> str:
    code, separator, remainder = value.partition(":")
    if not separator:
        return value
    display_code = format_taric_display(code) or code
    return f"{display_code}{separator}{remainder}"


def _dedupe(values: list[str] | tuple[str, ...]) -> list[str]:
    results: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in results:
            results.append(text)
    return results


def _money(value: float | Decimal | None) -> str:
    if value is None:
        return ""
    return str(value)
