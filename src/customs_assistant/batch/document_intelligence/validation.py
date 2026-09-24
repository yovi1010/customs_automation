"""Central validation for reconciled batch document bundles."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.fact_resolution import (
    PacketFactResolution, resolve_packet_facts, reconcile_fact_amounts,
)

from customs_assistant.batch.document_intelligence.legacy_link_migration import resolve_authoritative_entity_graph
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationGoodsLine,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentTriageDecision,
    DocumentType,
    ExtractionRunStatus,
    FieldVerificationVerdict,
    PacketDocumentChecklist,
    PacketDocumentChecklistItem,
    PacketDocumentChecklistStatus,
    SupportingFactReliability,
    TriageDecisionAudit,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyIssue,
    PacketIssueMateriality,
    PacketConsistencyReport,
    PacketConsistencyReviewer,
    PacketConsistencySeverity,
)
from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.models import CustomsMetadataValue  # noqa: TC001 - Pydantic field

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from customs_assistant.batch.declaration_lines import (
        DeclarationLineNormalizationResult,
    )


def _document_reference_aliases(value: str) -> set[str]:
    """Return stable aliases for canonical and localized document references."""

    normalized = " ".join(str(value or "").casefold().split())
    if not normalized:
        return set()
    aliases = {normalized, normalized.split("#pages=", 1)[0].strip()}
    aliases.update(
        match.casefold()
        for match in re.findall(r"[\w.-]+\.[a-z0-9]{2,8}", normalized)
    )
    return {alias for alias in aliases if alias}


def _document_references_overlap(
    source_documents: set[str],
    allowed_documents: set[str],
) -> bool:
    """Return whether source labels resolve to an allowed document reference."""

    source_aliases = {
        alias
        for source in source_documents
        for alias in _document_reference_aliases(source)
    }
    allowed_aliases = {
        alias
        for source in allowed_documents
        for alias in _document_reference_aliases(source)
    }
    return bool(source_aliases & allowed_aliases)


def _record_matches_selected_primary(record: DocumentRecord, bundle: DocumentBundle) -> bool:
    """Return whether a record is the selected primary invoice.

    Page-segment filenames (``file.pdf#pages=1``) must match the upload name
    stored on ``primary_goods_document`` after pinning.
    """

    selected_id = (bundle.primary_goods_document_id or "").strip()
    if selected_id and selected_id in {record.document_id, record.segment_id}:
        return True
    selected_name = (bundle.primary_goods_document or "").strip()
    if not selected_name:
        return False
    return _document_references_overlap(
        {record.filename, record.document_id or "", record.segment_id or ""},
        {selected_name, selected_id},
    )


class DocumentValidationStatus(StrEnum):
    """Overall document validation status."""

    PASS = "pass"
    REVIEW_REQUIRED = "review_required"
    BLOCKED = "blocked"


class DocumentValidationSeverity(StrEnum):
    """Validation issue severity."""

    INFO = "info"
    REVIEW_REQUIRED = "review_required"
    BLOCKING = "blocking"


class DocumentValidationEvidenceOption(BaseModel):
    """Structured source-bound option for one human review decision."""

    option_id: str
    value: CustomsMetadataValue = None
    document: str = ""
    page_range: list[int] = Field(default_factory=list)
    field_key: str = ""
    line_id: str = ""
    observation_ids: list[str] = Field(default_factory=list)
    safe_excerpt: str = ""


class DocumentValidationIssue(BaseModel):
    """One validation issue in a batch document bundle.

    Args:
        issue_id: Stable issue identifier.
        severity: Whether this issue blocks or requires review.
        field_key: Affected declaration/document field.
        document: Source document filename when known.
        page_range: One-based page range when known.
        message: Reviewer-facing issue message.
        evidence_snippets: Short supporting excerpts.
        suggested_action: Suggested reviewer action.
    """

    issue_id: str
    severity: DocumentValidationSeverity
    field_key: str = ""
    document: str = ""
    page_range: list[int] = Field(default_factory=list)
    message: str
    evidence_snippets: list[str] = Field(default_factory=list)
    evidence_options: list[DocumentValidationEvidenceOption] = Field(default_factory=list)
    suggested_action: str = ""
    blocks_stage: Literal["none", "evidence_approval", "decision", "filing_export"] | None = None
    related_issue_ids: tuple[str, ...] = ()
    confirmation_id: str = ""
    confirmation_reason: str = ""


class DocumentValidationReport(BaseModel):
    """Validation report for a reconciled batch document bundle.

    Args:
        status: Overall validation status.
        issues: Validation issues requiring reviewer attention.
        blocking_issue_count: Count of blocking issues.
        review_issue_count: Count of review-required issues.
        can_process: Whether downstream processing may continue.
        requires_primary_invoice_confirmation: Whether primary invoice review is required.
        document_checklist: Packet-level expected document-family checklist.
    """

    status: DocumentValidationStatus = DocumentValidationStatus.PASS
    issues: list[DocumentValidationIssue] = Field(default_factory=list)
    blocking_issue_count: int = Field(default=0, ge=0)
    review_issue_count: int = Field(default=0, ge=0)
    can_process: bool = True
    requires_primary_invoice_confirmation: bool = False
    document_checklist: PacketDocumentChecklist = Field(default_factory=PacketDocumentChecklist)
    fact_resolution: PacketFactResolution | None = None


PACKET_DOCUMENT_CHECKLIST_KEYS: tuple[str, ...] = (
    "commercial_invoice",
    "packing_list",
    "transport_document",
    "origin_proof",
    "customs_declaration",
    "freight_invoice",
    "technical_sheet",
)
_DEFAULT_EXPECTED_DOCUMENT_KEYS = frozenset({"commercial_invoice"})
_PACKET_DOCUMENT_CHECKLIST_LABELS: dict[str, str] = {
    "commercial_invoice": "Commercial invoice",
    "packing_list": "Packing list",
    "transport_document": "Transport document",
    "origin_proof": "Origin proof",
    "customs_declaration": "Customs declaration",
    "freight_invoice": "Freight invoice",
    "technical_sheet": "Technical sheet",
}
_PACKET_DOCUMENT_FAMILY_TYPES: dict[str, tuple[DocumentType, ...]] = {
    "commercial_invoice": (DocumentType.COMMERCIAL_INVOICE,),
    "packing_list": (DocumentType.PACKING_LIST,),
    "transport_document": (
        DocumentType.TRANSPORT_DOCUMENT,
        DocumentType.BILL_OF_LADING,
        DocumentType.CMR,
        DocumentType.AIR_WAYBILL,
    ),
    "origin_proof": (
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.SUPPLIER_DECLARATION,
    ),
    "customs_declaration": (
        DocumentType.CUSTOMS_DECLARATION,
        DocumentType.TEMPORARY_STORAGE_DECLARATION,
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
    ),
    "freight_invoice": (DocumentType.FREIGHT_INVOICE,),
    "technical_sheet": (
        DocumentType.TECHNICAL_SHEET,
        DocumentType.BILL_OF_MATERIALS,
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        DocumentType.CERTIFICATE_OF_QUALITY,
        DocumentType.INSPECTION_CERTIFICATE,
    ),
}
_MISSING_DOCUMENT_ACTIONS: dict[str, str] = {
    "commercial_invoice": ("Upload or identify the seller-to-buyer goods commercial invoice before processing."),
    "origin_proof": ("Upload or mark the expected origin proof, or record why it is not required for this packet."),
}
_AMBIGUOUS_DOCUMENT_ACTIONS: dict[str, str] = {
    "commercial_invoice": (
        "Select the seller-to-buyer goods commercial invoice and set other invoice-like documents to supporting or ignore."
    ),
}
_CHECKLIST_ISSUE_FIELD_KEY = "document.checklist"


def build_packet_document_checklist(
    bundle: DocumentBundle,
    *,
    expected_document_keys: Iterable[str] | None = None,
    not_required_document_keys: Iterable[str] | None = None,
) -> PacketDocumentChecklist:
    """Build a deterministic packet-level expected document checklist.

    Args:
        bundle: Reconciled shipment document bundle.
        expected_document_keys: Optional document-family keys that are expected
            for this packet in addition to the commercial invoice.
        not_required_document_keys: Optional document-family keys that have
            been explicitly determined not required for this packet.

    Returns:
        Ordered checklist with conservative present, missing, ambiguous,
        not_required, or not_checked status values.
    """

    expected_keys = set(_DEFAULT_EXPECTED_DOCUMENT_KEYS)
    expected_keys.update(_normalize_checklist_keys(expected_document_keys))
    not_required_keys = _normalize_checklist_keys(not_required_document_keys)
    not_required_keys.difference_update(expected_keys)

    items: list[PacketDocumentChecklistItem] = []
    for key in PACKET_DOCUMENT_CHECKLIST_KEYS:
        matching_records = _document_family_records(bundle, key)
        document_refs = [_document_ref(record) for record in matching_records]
        document_refs = [ref for ref in document_refs if ref]
        label = _PACKET_DOCUMENT_CHECKLIST_LABELS[key]

        if len(matching_records) == 1:
            items.append(
                PacketDocumentChecklistItem(
                    key=key,
                    label=label,
                    status=PacketDocumentChecklistStatus.PRESENT,
                    document_refs=document_refs,
                )
            )
            continue

        if len(matching_records) > 1:
            items.append(
                PacketDocumentChecklistItem(
                    key=key,
                    label=label,
                    status=PacketDocumentChecklistStatus.AMBIGUOUS,
                    document_refs=document_refs,
                    issue_id=f"document_checklist_ambiguous:{key}",
                    suggested_action=_AMBIGUOUS_DOCUMENT_ACTIONS.get(
                        key,
                        f"Confirm which document should satisfy the {label.lower()} checklist item.",
                    ),
                )
            )
            continue

        if key in expected_keys:
            items.append(
                PacketDocumentChecklistItem(
                    key=key,
                    label=label,
                    status=PacketDocumentChecklistStatus.MISSING,
                    issue_id=f"document_checklist_missing:{key}",
                    suggested_action=_MISSING_DOCUMENT_ACTIONS.get(
                        key,
                        f"Upload or mark the expected {label.lower()} for this packet.",
                    ),
                )
            )
            continue

        if key in not_required_keys:
            items.append(
                PacketDocumentChecklistItem(
                    key=key,
                    label=label,
                    status=PacketDocumentChecklistStatus.NOT_REQUIRED,
                )
            )
            continue

        items.append(
            PacketDocumentChecklistItem(
                key=key,
                label=label,
                status=PacketDocumentChecklistStatus.NOT_CHECKED,
                suggested_action=("No packet-specific expectation has been configured for this document family."),
            )
        )

    return PacketDocumentChecklist(items=items)


def _normalize_checklist_keys(values: Iterable[str] | None) -> set[str]:
    """Return supported checklist keys using the canonical key vocabulary."""

    if values is None:
        return set()
    supported = set(PACKET_DOCUMENT_CHECKLIST_KEYS)
    return {
        value.strip().casefold().replace("-", "_")
        for value in values
        if value and value.strip().casefold().replace("-", "_") in supported
    }


def _document_family_records(
    bundle: DocumentBundle,
    key: str,
) -> list[DocumentRecord]:
    """Return records matching one packet document checklist family."""

    records = bundle.documents
    if key == "commercial_invoice":
        primary_invoice_records = sorted(
            (
                record
                for record in records
                if record.document_type == DocumentType.COMMERCIAL_INVOICE
                and record.role == DocumentRole.PRIMARY_GOODS_INVOICE
            ),
            key=lambda record: (
                (record.filename or "").casefold(),
                tuple(record.page_range),
                record.segment_id,
            ),
        )
        if len(primary_invoice_records) > 1:
            return [
                record
                for record in primary_invoice_records
                if not _record_has_unconfirmed_material_triage_disagreement(record)
            ]
        primary_filename = (bundle.primary_goods_document or "").strip()
        if primary_filename:
            selected_primary = [
                record
                for record in primary_invoice_records
                if _record_matches_selected_primary(record, bundle)
                and not _record_has_unconfirmed_material_triage_disagreement(record)
            ]
            if selected_primary:
                return selected_primary
        if primary_invoice_records:
            return [
                record
                for record in primary_invoice_records
                if not _record_has_unconfirmed_material_triage_disagreement(record)
            ]

    document_types = set(_PACKET_DOCUMENT_FAMILY_TYPES[key])
    return sorted(
        (
            record
            for record in records
            if record.document_type in document_types
            and record.role != DocumentRole.IGNORE
            and (key != "customs_declaration" or record.reviewer_confirmed)
            and not _record_has_unconfirmed_material_triage_disagreement(record)
        ),
        key=lambda record: (
            (record.filename or "").casefold(),
            tuple(record.page_range),
            record.segment_id,
        ),
    )


def _document_ref(record: DocumentRecord) -> str:
    """Return a stable reviewer-facing document reference."""

    return record.filename or record.segment_id or record.title


def _record_has_unconfirmed_material_triage_disagreement(record: DocumentRecord) -> bool:
    """Return whether a record must not satisfy checklist families yet."""

    if record.reviewer_confirmed:
        return False
    material_scopes = {"family", "role", "legal_use"}
    if any(scope in material_scopes for scope in record.triage_disagreement_scope):
        return True
    return any(any(scope in material_scopes for scope in audit.disagreement_scope) for audit in record.triage_audits)


class DocumentValidationEngine:
    """Validate reconciled document bundles before batch extraction."""

    _MATERIAL_TRIAGE_MISSING_SIGNAL = "legal_material_triage_disagreement"
    _MATERIAL_TRIAGE_FINAL_REASON = "legal_material_disagreement_needs_review"
    _MATERIAL_TRIAGE_FALLBACK_SCOPES = {"family", "role", "legal_use"}
    _TRIAGE_SCOPE_LABELS = {
        "family": "document type",
        "role": "document role",
        "legal_use": "legal use",
        "extraction_profile": "extraction profile",
    }
    _PRIMARY_DISALLOWED_TYPES = {
        DocumentType.CREDIT_NOTE,
        DocumentType.FREIGHT_INVOICE,
        DocumentType.SERVICE_INVOICE,
        DocumentType.NOTICE_OF_ARRIVAL,
        DocumentType.DISPATCH_INSTRUCTION,
        DocumentType.INSURANCE_CERTIFICATE,
        DocumentType.PAYMENT_ORDER,
        DocumentType.CUSTOMS_DECLARATION,
        DocumentType.TEMPORARY_STORAGE_DECLARATION,
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        DocumentType.CERTIFICATE_OF_QUALITY,
        DocumentType.INSPECTION_CERTIFICATE,
        DocumentType.HEALTH_CERTIFICATE,
        DocumentType.RULES_OR_GUIDANCE,
        DocumentType.INSTRUCTION_PAGE,
        DocumentType.OTHER,
        DocumentType.UNKNOWN,
    }
    _CERTIFICATE_TYPES = {
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.NON_MANIPULATION_STATEMENT,
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ANALYSIS,
        DocumentType.CERTIFICATE_OF_QUALITY,
        DocumentType.INSPECTION_CERTIFICATE,
        DocumentType.HEALTH_CERTIFICATE,
    }

    def validate(
        self,
        bundle: DocumentBundle,
        *,
        expected_document_keys: Iterable[str] | None = None,
        not_required_document_keys: Iterable[str] | None = None,
        packet_consistency_report: PacketConsistencyReport | None = None,
        selected_values: Mapping[str, str] | None = None,
    ) -> DocumentValidationReport:
        """Validate a document bundle.

        Args:
            bundle: Reconciled shipment document bundle.
            expected_document_keys: Optional document-family keys that are
                expected for this packet.
            not_required_document_keys: Optional document-family keys that have
                been determined not required for this packet.
            packet_consistency_report: Optional precomputed deterministic or
                merged packet consistency report.

        Returns:
            Typed validation report.

        Raises:
            None.
        """

        resolve_authoritative_entity_graph(bundle)
        if packet_consistency_report is None:
            packet_consistency_report = PacketConsistencyReviewer().review(bundle)
        resolution = resolve_packet_facts(bundle, consistency_report=packet_consistency_report, selected_values=selected_values)
        document_checklist = build_packet_document_checklist(
            bundle,
            expected_document_keys=expected_document_keys,
            not_required_document_keys=not_required_document_keys,
        )
        issues: list[DocumentValidationIssue] = []
        issues.extend(self._entity_graph_migration_issues(bundle))
        issues.extend(self._primary_invoice_issues(bundle))
        issues.extend(self._triage_disagreement_issues(bundle.documents))
        issues.extend(self._ocr_quality_issues(bundle.documents))
        issues.extend(self._bundle_conflict_issues(bundle))
        issues.extend(self._invoice_fact_issues(bundle))
        issues.extend(self._goods_identity_issues(bundle))
        issues.extend(self._totals_reconciliation_issues(bundle))
        issues.extend(self._origin_consistency_issues(bundle))
        issues.extend(self._certificate_completeness_issues(bundle.documents))
        issues.extend(self._certificate_goods_coverage_issues(bundle))
        if expected_document_keys is not None:
            issues.extend(self._document_checklist_issues(document_checklist))
        issues.extend(
            self._packet_consistency_issues(
                bundle,
                packet_consistency_report=packet_consistency_report,
            )
        )
        return self._report_from_issues(
            self._resolve_field_issues(issues, resolution),
            document_checklist=document_checklist, fact_resolution=resolution,
        )

    def merge_packet_consistency_report(
        self,
        report: DocumentValidationReport,
        packet_consistency_report: PacketConsistencyReport,
    ) -> DocumentValidationReport:
        """Merge material canonical packet findings into an existing report.

        Precomputed validation reports are authoritative for their existing
        findings, but must not hide canonical packet conflicts computed during
        finalization. Existing issue IDs are preserved once; aggregate counts
        retain any legacy count-only findings from the precomputed report.
        """

        issues = [issue.model_copy(deep=True) for issue in report.issues]
        known_ids = {issue.issue_id for issue in issues}
        for issue in sorted(packet_consistency_report.issues, key=lambda item: item.issue_id):
            if issue.materiality != PacketIssueMateriality.MATERIAL:
                continue
            mapped = self._packet_consistency_issue_to_validation_issue(issue)
            if mapped.issue_id not in known_ids:
                issues.append(mapped)
                known_ids.add(mapped.issue_id)

        old_blocking = sum(
            issue.severity is DocumentValidationSeverity.BLOCKING
            for issue in report.issues
        )
        old_review = sum(
            issue.severity is DocumentValidationSeverity.REVIEW_REQUIRED
            for issue in report.issues
        )
        blocking_count = (
            max(0, report.blocking_issue_count - old_blocking)
            + sum(issue.severity is DocumentValidationSeverity.BLOCKING for issue in issues)
        )
        review_count = (
            max(0, report.review_issue_count - old_review)
            + sum(issue.severity is DocumentValidationSeverity.REVIEW_REQUIRED for issue in issues)
        )
        status = (
            DocumentValidationStatus.BLOCKED
            if report.status is DocumentValidationStatus.BLOCKED or blocking_count
            else DocumentValidationStatus.REVIEW_REQUIRED
            if report.status is DocumentValidationStatus.REVIEW_REQUIRED or review_count
            else DocumentValidationStatus.PASS
        )
        return report.model_copy(update={
            "status": status,
            "issues": issues,
            "blocking_issue_count": blocking_count,
            "review_issue_count": review_count,
            "can_process": report.can_process and blocking_count == 0,
        }, deep=True)

    def _resolve_field_issues(
        self, issues: list[DocumentValidationIssue], resolution: PacketFactResolution,
    ) -> list[DocumentValidationIssue]:
        """Retain legacy issue IDs as audit evidence, using one field decision."""
        output = []
        related: dict[str, list[str]] = {}
        for issue in issues:
            fact = resolution.fact(issue.field_key)
            same_evidence = resolution.covers_values(issue.field_key, issue.evidence_snippets)
            candidate_issue = issue.issue_id.startswith(("bundle_conflict:", "confirmation_required:"))
            comparison_issue = issue.issue_id.startswith((
                "packet_consistency:party_mismatch:", "packet_consistency:transport_mismatch:",
                "packet_consistency:single_source:",
            ))
            # Explicit financial/coverage blockers and unknown rule families are
            # never waived merely because the comparison happens to agree.
            if fact and issue.severity != DocumentValidationSeverity.BLOCKING and (
                (candidate_issue and same_evidence)
                or (comparison_issue and (same_evidence or issue.issue_id.startswith("packet_consistency:single_source:")))
            ) and fact.state != "missing_uncertain":
                related.setdefault(fact.field_key, []).append(issue.issue_id)
                issue = issue.model_copy(update={
                    "severity": DocumentValidationSeverity.INFO, "blocks_stage": "none",
                    "suggested_action": "Field disposition is recorded by the canonical fact resolution.",
                })
            elif fact and candidate_issue and issue.severity != DocumentValidationSeverity.BLOCKING:
                # An ungrounded extractor assertion cannot overrule the field
                # policy and stop classification. Preserve it for completion /
                # filing review; uncertainty is not a fabricated Diffs choice.
                issue = issue.model_copy(update={"blocks_stage": "filing_export"})
            output.append(issue)
        for field in resolution.matrix.fields:
            if not field.requires_question and field.review_reason != "invoice_arithmetic":
                continue
            output.append(DocumentValidationIssue(
                issue_id=f"fact_resolution:{field.field_key}",
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                blocks_stage=("evidence_approval" if field.requires_question else "filing_export"),
                field_key=field.field_key,
                document=field.sources[0].source_document if field.sources else "",
                page_range=field.sources[0].page_range if field.sources else [],
                message=(("Printed row amount conflicts with quantity times unit price."
                          if field.field_key.startswith("goods-line:")
                          else "Printed invoice total conflicts with its line amounts or adjustments.")
                         if field.review_reason == "invoice_arithmetic"
                         else "The field has multiple credible source interpretations."),
                evidence_snippets=[source.excerpt for source in field.sources if source.excerpt],
                suggested_action="Review the source evidence and correct or confirm the field.",
                related_issue_ids=tuple(sorted(related.get(field.field_key, []))),
            ))
        return output

    def _goods_identity_issues(self, bundle: DocumentBundle) -> list[DocumentValidationIssue]:
        """Surface missing merchandise identity before any classification call."""
        from customs_assistant.batch.declaration_lines import goods_identity_requires_review, normalize_declaration_lines

        normalized = normalize_declaration_lines(
            bundle.declaration_facts,
            primary_goods_document=bundle.primary_goods_document,
            primary_goods_document_id=bundle.primary_goods_document_id,
            entity_graph=bundle.entity_graph,
            document_records=bundle.documents,
        )
        descriptions = {line.source_line_id: line.description for line in normalized.lines}
        issues: list[DocumentValidationIssue] = []
        for line in bundle.declaration_facts.goods.lines:
            if line.quantity is None and line.value is None:
                continue
            if line.source_document_type not in {DocumentType.COMMERCIAL_INVOICE, DocumentType.UNKNOWN}:
                continue
            description = descriptions.get(line.line_id, self._declaration_fact_value_text(line.description))
            if not goods_identity_requires_review(description):
                continue
            anchors = line.description.anchors if line.description else []
            issues.append(DocumentValidationIssue(
                issue_id=f"goods.identity_requires_review:{line.line_id}",
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="goods.description",
                document=anchors[0].source_document if anchors else "",
                page_range=sorted({a.page_number for a in anchors if a.page_number is not None}),
                message="The merchandise description is missing or contains only packaging information.",
                suggested_action="Confirm the goods description from invoice or uniquely linked source evidence.",
            ))
        return issues

    def _entity_graph_migration_issues(self, bundle: DocumentBundle) -> list[DocumentValidationIssue]:
        """Expose failed historical filename-link migration as reviewable blockers."""

        return [
            DocumentValidationIssue(
                issue_id=issue.issue_id,
                severity=(
                    DocumentValidationSeverity.BLOCKING
                    if issue.severity == "blocking"
                    else DocumentValidationSeverity.REVIEW_REQUIRED
                ),
                field_key="document.relationship",
                document=issue.filename,
                message=issue.message,
                suggested_action=(
                    "Resolve the packet document identity and explicitly confirm the relationship before processing."
                ),
            )
            for issue in bundle.entity_graph.migration_issues
        ]

    def validate_pre_decision(
        self,
        bundle: DocumentBundle,
        *,
        existing_report: DocumentValidationReport | None = None,
    ) -> DocumentValidationReport:
        """Validate packet readiness immediately before decision processing.

        Args:
            bundle: Reconciled shipment document bundle after extraction.
            existing_report: Optional report from earlier bundle validation.

        Returns:
            Validation report augmented with deterministic processability
            blockers for unsafe zero-line or missing-value packets.
        """

        report = existing_report or self.validate(bundle)
        return self.with_pre_decision_issues(report, bundle)

    def with_pre_decision_issues(
        self,
        report: DocumentValidationReport,
        bundle: DocumentBundle,
    ) -> DocumentValidationReport:
        """Return ``report`` augmented with pre-decision processability issues.

        Args:
            report: Existing validation report to preserve.
            bundle: Reconciled shipment document bundle after extraction.

        Returns:
            A report with any missing pre-decision blockers merged and
            aggregate status fields recalculated.
        """

        issues = list(report.issues)
        seen_issue_ids = {issue.issue_id for issue in issues}
        for issue in self._pre_decision_readiness_issues(bundle):
            if issue.issue_id in seen_issue_ids:
                continue
            issues.append(issue)
            seen_issue_ids.add(issue.issue_id)
        return self._report_from_issues(
            issues,
            document_checklist=report.document_checklist,
            fact_resolution=report.fact_resolution,
        )

    def validate_for_approval(
        self,
        bundle: DocumentBundle,
        *,
        existing_report: DocumentValidationReport | None = None,
        selected_values: Mapping[str, str] | None = None,
    ) -> DocumentValidationReport:
        """Validate stricter material evidence required for document approval."""

        # A stored report describes an earlier evidence revision. Recompute all
        # owned checks against the reviewed projection, preserving external rules.
        checklist = existing_report.document_checklist.items if existing_report else []
        expected = {item.key for item in checklist if (item.issue_id or "").startswith("document_checklist_")}
        not_required = {item.key for item in checklist if item.status == PacketDocumentChecklistStatus.NOT_REQUIRED}
        fresh = self.validate(
            bundle, expected_document_keys=expected | {"commercial_invoice"} if expected else None,
            not_required_document_keys=not_required or None,
            selected_values=selected_values,
        )
        if existing_report is not None:
            fresh_ids = {issue.issue_id for issue in fresh.issues}
            owned_prefixes = (
                "bundle_conflict:", "confirmation_required:", "missing_information:", "missing_fact:",
                "packet_consistency:", "fact_resolution:", "invoice_arithmetic:", "pre_decision_",
                "triage_disagreement:", "ocr_quality:", "ocr_routing_review:", "goods.identity_requires_review:",
                "invalid_primary_type:", "invalid_primary_selection:", "document_checklist_",
                "certificate_markers_missing:", "certificate_goods_row_coverage:", "certificate_origin_country_conflict:",
            )
            owned_ids = {
                "missing_primary_goods_invoice", "multiple_primary_goods_invoices",
                "primary_invoice_missing_goods_value_table", "invoice_line_extraction_not_checked",
                "invoice_line_extraction_failed", "invoice_line_coverage_incomplete",
                "invoice_material_verifier_dispute", "origin_country_mismatch",
            }
            for issue in existing_report.issues:
                if (issue.issue_id not in fresh_ids and issue.issue_id not in owned_ids
                        and not issue.issue_id.startswith(owned_prefixes)):
                    fresh.issues.append(issue)
        report = self.with_pre_decision_issues(fresh, bundle)
        issues = list(report.issues)
        seen_issue_ids = {issue.issue_id for issue in issues}
        for issue in self._invoice_extraction_approval_issues(bundle):
            if issue.issue_id in seen_issue_ids:
                continue
            issues.append(issue)
            seen_issue_ids.add(issue.issue_id)
        return self._report_from_issues(
            issues,
            document_checklist=report.document_checklist,
            fact_resolution=report.fact_resolution,
        )

    def _document_checklist_issues(
        self,
        checklist: PacketDocumentChecklist,
    ) -> list[DocumentValidationIssue]:
        """Return validation issues for missing or ambiguous expected documents."""

        issues: list[DocumentValidationIssue] = []
        for item in checklist.items:
            if not item.issue_id:
                continue
            if item.status == PacketDocumentChecklistStatus.MISSING:
                issues.append(
                    DocumentValidationIssue(
                        issue_id=item.issue_id,
                        severity=(
                            DocumentValidationSeverity.BLOCKING
                            if item.key == "commercial_invoice"
                            else DocumentValidationSeverity.REVIEW_REQUIRED
                        ),
                        field_key=_CHECKLIST_ISSUE_FIELD_KEY,
                        message=f"{item.label} is missing from the packet.",
                        evidence_snippets=[f"Expected document: {item.label}"],
                        suggested_action=item.suggested_action,
                    )
                )
                continue
            if item.status == PacketDocumentChecklistStatus.AMBIGUOUS:
                issues.append(
                    DocumentValidationIssue(
                        issue_id=item.issue_id,
                        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                        field_key=_CHECKLIST_ISSUE_FIELD_KEY,
                        message=(f"{item.label} has multiple possible packet documents and needs confirmation."),
                        evidence_snippets=list(item.document_refs),
                        suggested_action=item.suggested_action,
                    )
                )
        return issues

    def _primary_invoice_issues(self, bundle: DocumentBundle) -> list[DocumentValidationIssue]:
        """Return issues for primary goods invoice selection."""

        issues: list[DocumentValidationIssue] = []
        primary_role_records = [
            document for document in bundle.documents if document.role == DocumentRole.PRIMARY_GOODS_INVOICE
        ]
        commercial_primary_records = [
            document for document in primary_role_records if document.document_type == DocumentType.COMMERCIAL_INVOICE
        ]
        confirmed_primary_records = [
            document
            for document in commercial_primary_records
            if _record_matches_selected_primary(document, bundle)
        ]
        if not confirmed_primary_records:
            issues.append(
                DocumentValidationIssue(
                    issue_id="missing_primary_goods_invoice",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="document.primary_goods_document",
                    message="No confirmed seller-to-buyer goods commercial invoice is selected.",
                    suggested_action="Mark exactly one goods commercial invoice segment as primary.",
                )
            )
        if len(commercial_primary_records) > 1:
            issues.append(
                DocumentValidationIssue(
                    issue_id="multiple_primary_goods_invoices",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="document.primary_goods_document",
                    message="Multiple plausible primary commercial invoice segments need reviewer selection.",
                    evidence_snippets=[document.filename for document in commercial_primary_records],
                    suggested_action="Keep one primary invoice and set the others to supporting or ignore.",
                )
            )
        if (
            confirmed_primary_records
            and not self._primary_invoice_has_goods_value_table(bundle)
            and not self._has_explicit_invoice_value_missing_review(bundle)
        ):
            issues.append(
                DocumentValidationIssue(
                    issue_id="primary_invoice_missing_goods_value_table",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="document.primary_goods_document",
                    document=bundle.primary_goods_document,
                    page_range=list(confirmed_primary_records[0].page_range),
                    message=("Selected primary commercial invoice does not contain a usable goods/value table."),
                    suggested_action=(
                        "Select the commercial invoice page with seller, buyer, goods rows, quantities, and values."
                    ),
                )
            )
        for record in primary_role_records:
            if (
                record.document_type in self._PRIMARY_DISALLOWED_TYPES
                or record.document_type != DocumentType.COMMERCIAL_INVOICE
            ):
                issues.append(
                    DocumentValidationIssue(
                        issue_id=f"invalid_primary_type:{record.filename}",
                        severity=DocumentValidationSeverity.BLOCKING,
                        field_key="document.primary_goods_document",
                        document=record.filename,
                        page_range=list(record.page_range),
                        message=(
                            "Only a seller-to-buyer goods commercial invoice can be used as the primary document."
                        ),
                        evidence_snippets=[record.document_type.value],
                        suggested_action="Change the segment role or document type before processing.",
                    )
                )
        for record in bundle.documents:
            if record.primary_invoice_selection_decision != "rejected_explicit_primary_ineligible":
                continue
            stable_id = record.document_id or record.segment_id or record.filename
            issues.append(
                DocumentValidationIssue(
                    issue_id=f"invalid_primary_selection:{stable_id}",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="document.primary_goods_document",
                    document=record.filename,
                    page_range=list(record.page_range),
                    message=(
                        "The selected upload is not an eligible seller-to-buyer "
                        "goods commercial invoice."
                    ),
                    evidence_snippets=list(record.primary_invoice_selection_reasons),
                    suggested_action=(
                        "Select exactly one eligible commercial invoice segment "
                        "or clear the upload-level primary selection."
                    ),
                )
            )
        return issues

    @staticmethod
    def _has_explicit_invoice_value_missing_review(bundle: DocumentBundle) -> bool:
        """Return whether missing value evidence is already surfaced for review."""

        value_missing_keys = {
            "commercial_invoice_value",
            "invoice_total",
            "invoice.goods_value",
            "invoice.total_amount",
        }
        missing = {str(field) for field in bundle.missing_information}
        missing.update(str(field) for field in bundle.valuation_evidence.missing_fields)
        missing.update(warning.field_key for warning in bundle.declaration_facts.missing_source_warnings)
        return bool(missing & value_missing_keys)

    def _pre_decision_readiness_issues(
        self,
        bundle: DocumentBundle,
    ) -> list[DocumentValidationIssue]:
        """Return blockers that must stop a packet before decision processing."""

        primary_record = self._confirmed_primary_invoice_record(bundle)
        if primary_record is None:
            return []

        source_document_types = {
            document.filename: document.document_type for document in bundle.documents if document.filename
        }
        primary_documents = self._primary_invoice_documents(bundle)
        normalization = self._normalize_primary_declaration_lines(
            bundle,
            source_document_types=source_document_types,
            primary_documents=primary_documents,
        )

        issues: list[DocumentValidationIssue] = []
        if not normalization.lines:
            issues.append(
                self._pre_decision_no_lines_issue(
                    bundle,
                    primary_record,
                    source_document_types=source_document_types,
                    primary_documents=primary_documents,
                )
            )
            issues.extend(
                self._primary_fact_quantity_unit_review_issues(
                    bundle,
                    primary_record,
                    source_document_types=source_document_types,
                    primary_documents=primary_documents,
                )
            )
            return issues

        if not any(self._normalized_line_has_declarable_value(line) for line in normalization.lines):
            issues.append(
                DocumentValidationIssue(
                    issue_id="pre_decision_goods_line_missing_quantity_or_value",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="goods.line_items",
                    document=bundle.primary_goods_document or primary_record.filename,
                    page_range=list(primary_record.page_range),
                    message=(
                        "Primary invoice goods lines are present but none has a usable "
                        "product description plus quantity or line value."
                    ),
                    evidence_snippets=[self._normalized_line_summary(line) for line in normalization.lines[:3]],
                    suggested_action=(
                        "Promote candidate goods line details only after confirming the "
                        "primary invoice row, or re-run OCR and correct the invoice table "
                        "before processing."
                    ),
                )
            )

        if not self._primary_invoice_value_and_currency_known(
            bundle,
            primary_documents=primary_documents,
        ) and not self._has_explicit_invoice_value_missing_review(bundle):
            issues.append(
                DocumentValidationIssue(
                    issue_id="pre_decision_invoice_value_currency_missing",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="invoice.total_amount",
                    document=bundle.primary_goods_document or primary_record.filename,
                    page_range=list(primary_record.page_range),
                    message=(
                        "Primary invoice total amount and transaction currency are not ready for declaration valuation."
                    ),
                    suggested_action=(
                        "Confirm the invoice total and currency, accept credit note "
                        "adjustments where applicable, or mark freight split unavailable "
                        "only after recording the valuation assumption."
                    ),
                )
            )
        issues.extend(
            self._quantity_unit_review_issues(
                bundle,
                primary_record,
                normalization,
                source_document_types=source_document_types,
                primary_documents=primary_documents,
            )
        )
        return issues

    def _quantity_unit_review_issues(
        self,
        bundle: DocumentBundle,
        primary_record: DocumentRecord,
        normalization: DeclarationLineNormalizationResult,
        *,
        source_document_types: dict[str, DocumentType],
        primary_documents: set[str],
    ) -> list[DocumentValidationIssue]:
        """Return review issues for value-ready lines missing quantity/unit."""

        for line in normalization.lines:
            description = str(getattr(line, "description", "") or "").strip()
            value = str(getattr(line, "value", "") or "").strip()
            quantity = getattr(line, "quantity", None)
            unit = str(getattr(line, "unit", "") or "").strip()
            if not description or not value or (quantity is not None and unit):
                continue
            supporting_snippets = self._supporting_goods_candidate_snippets(
                bundle,
                source_document_types=source_document_types,
                primary_documents=primary_documents,
            )
            if not supporting_snippets:
                continue
            snippets = [
                f"Primary line: {self._normalized_line_summary(line)}",
                *supporting_snippets,
            ]
            return [
                DocumentValidationIssue(
                    issue_id="pre_decision_goods_line_quantity_unit_needs_review",
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key="goods.quantity",
                    document=bundle.primary_goods_document or primary_record.filename,
                    page_range=list(primary_record.page_range),
                    message=("Primary invoice goods line has value evidence but missing quantity or unit evidence."),
                    evidence_snippets=self._dedupe_strings(
                        snippets,
                        limit=6,
                        max_len=180,
                    ),
                    suggested_action=(
                        "Confirm quantity and unit from the primary invoice or promote "
                        "supporting-document quantity evidence only after confirming it "
                        "matches the selected goods line."
                    ),
                )
            ]
        return []

    def _primary_fact_quantity_unit_review_issues(
        self,
        bundle: DocumentBundle,
        primary_record: DocumentRecord,
        *,
        source_document_types: dict[str, DocumentType],
        primary_documents: set[str],
    ) -> list[DocumentValidationIssue]:
        """Return quantity/unit review issues from suppressed primary facts."""

        for line in bundle.declaration_facts.goods.lines:
            source_documents = self._goods_line_source_documents(line)
            if not source_documents & primary_documents:
                continue
            description = self._declaration_fact_value_text(line.description)
            value = self._declaration_fact_value_text(line.value)
            quantity = self._declaration_fact_value_text(line.quantity)
            unit = self._declaration_fact_value_text(line.unit)
            if not description or not value or (quantity and unit):
                continue
            supporting_snippets = self._supporting_goods_candidate_snippets(
                bundle,
                source_document_types=source_document_types,
                primary_documents=primary_documents,
            )
            if not supporting_snippets:
                continue
            snippets = [
                f"Primary line: {self._declaration_goods_line_summary(line)}",
                *supporting_snippets,
            ]
            return [
                DocumentValidationIssue(
                    issue_id="pre_decision_goods_line_quantity_unit_needs_review",
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key="goods.quantity",
                    document=bundle.primary_goods_document or primary_record.filename,
                    page_range=list(primary_record.page_range),
                    message=("Primary invoice goods line has value evidence but missing quantity or unit evidence."),
                    evidence_snippets=self._dedupe_strings(
                        snippets,
                        limit=6,
                        max_len=180,
                    ),
                    suggested_action=(
                        "Confirm quantity and unit from the primary invoice or promote "
                        "supporting-document quantity evidence only after confirming it "
                        "matches the selected goods line."
                    ),
                )
            ]
        return []

    @staticmethod
    def _goods_line_source_documents(line: DeclarationGoodsLine) -> set[str]:
        """Return source documents anchoring a declaration goods line."""

        return {anchor.source_document for fact in line.facts() for anchor in fact.anchors if anchor.source_document}

    @staticmethod
    def _declaration_fact_value_text(fact: DeclarationFact | None) -> str:
        """Return a compact fact value for validation summaries."""

        if fact is None or fact.value is None:
            return ""
        return str(fact.value).strip()

    def _declaration_goods_line_summary(self, line: DeclarationGoodsLine) -> str:
        """Return a bounded reviewer summary for a declaration goods line."""

        parts = [self._declaration_fact_value_text(line.description)]
        quantity = self._declaration_fact_value_text(line.quantity)
        unit = self._declaration_fact_value_text(line.unit)
        if quantity:
            parts.append(f"qty {quantity}{(' ' + unit) if unit else ''}")
        value = self._declaration_fact_value_text(line.value)
        currency = self._declaration_fact_value_text(line.currency)
        if value:
            parts.append(f"value {value}{(' ' + currency) if currency else ''}")
        return " | ".join(part for part in parts if part)[:180]

    def _confirmed_primary_invoice_record(
        self,
        bundle: DocumentBundle,
    ) -> DocumentRecord | None:
        """Return the selected primary commercial invoice record, if valid."""

        primary_document = (bundle.primary_goods_document or "").strip()
        if not primary_document:
            return None
        return next(
            (
                document
                for document in bundle.documents
                if document.filename == primary_document
                and document.document_type == DocumentType.COMMERCIAL_INVOICE
                and document.role == DocumentRole.PRIMARY_GOODS_INVOICE
            ),
            None,
        )

    def _primary_invoice_documents(self, bundle: DocumentBundle) -> set[str]:
        """Return selected commercial-invoice scope document names."""

        primary_documents = set(bundle.primary_invoice_scope_documents(include_adjustments=False))
        if bundle.primary_goods_document:
            primary_documents.add(bundle.primary_goods_document)
        return {document for document in primary_documents if document}

    def _normalize_primary_declaration_lines(
        self,
        bundle: DocumentBundle,
        *,
        source_document_types: dict[str, DocumentType],
        primary_documents: set[str],
    ) -> DeclarationLineNormalizationResult:
        """Normalize lines using the same primary-invoice scope as the pipeline."""

        from customs_assistant.batch.declaration_lines import normalize_declaration_lines

        return normalize_declaration_lines(
            bundle.declaration_facts,
            source_document_types=source_document_types,
            primary_goods_document=bundle.primary_goods_document,
            primary_invoice_scope_documents=sorted(primary_documents),
            primary_goods_document_id=bundle.primary_goods_document_id,
            primary_invoice_scope_document_ids=[
                document.document_id or document.segment_id
                for document in bundle.documents
                if document.filename in primary_documents and (document.document_id or document.segment_id)
            ],
            entity_graph=bundle.entity_graph,
            document_records=bundle.documents,
        )

    def _pre_decision_no_lines_issue(
        self,
        bundle: DocumentBundle,
        primary_record: DocumentRecord,
        *,
        source_document_types: dict[str, DocumentType],
        primary_documents: set[str],
    ) -> DocumentValidationIssue:
        """Build the zero-line blocker with optional supporting rescue hints."""

        rescue_snippets = self._supporting_goods_candidate_snippets(
            bundle,
            source_document_types=source_document_types,
            primary_documents=primary_documents,
        )
        if rescue_snippets:
            message = (
                "Primary commercial invoice did not yield declaration goods lines; "
                "supporting-document candidates require reviewer promotion before processing."
            )
            suggested_action = (
                "Have a reviewer select primary invoice scope and explicitly promote "
                "a candidate goods line only after confirming it belongs to the primary "
                "commercial invoice, manually enter the reviewed row, or re-run OCR "
                "for the invoice page."
            )
        else:
            message = "Primary commercial invoice did not yield declaration goods lines."
            suggested_action = (
                "Select primary invoice scope, re-run OCR for unreadable invoice "
                "pages, or manually enter and promote a reviewed goods line before processing."
            )
        return DocumentValidationIssue(
            issue_id="pre_decision_no_normalized_goods_lines",
            severity=DocumentValidationSeverity.BLOCKING,
            field_key="goods.line_items",
            document=bundle.primary_goods_document or primary_record.filename,
            page_range=list(primary_record.page_range),
            message=message,
            evidence_snippets=rescue_snippets,
            suggested_action=suggested_action,
        )

    def _supporting_goods_candidate_snippets(
        self,
        bundle: DocumentBundle,
        *,
        source_document_types: dict[str, DocumentType],
        primary_documents: set[str],
    ) -> list[str]:
        """Return sanitized supporting-line summaries for reviewer rescue."""

        from customs_assistant.batch.declaration_lines import normalize_declaration_lines

        snippets = self._supporting_store_goods_candidate_snippets(bundle)
        all_lines = normalize_declaration_lines(
            bundle.declaration_facts,
            source_document_types={},
            entity_graph=bundle.entity_graph,
            document_records=bundle.documents,
        ).lines
        for line in all_lines:
            source_documents = {
                reference.source_document for reference in line.document_references if reference.source_document
            }
            if source_documents & primary_documents:
                continue
            if not self._normalized_line_has_declarable_value(line):
                continue
            document = self._supporting_line_document(
                line,
                source_documents=source_documents,
                source_document_types=source_document_types,
            )
            snippets.append(f"Candidate from {document}: {self._normalized_line_summary(line, include_value=False)}")
            if len(snippets) >= 5:
                break
        for goods_line in bundle.declaration_facts.goods.lines:
            anchors = [anchor for fact in goods_line.facts() for anchor in fact.anchors]
            if not anchors:
                continue
            resolved_records = [bundle._record_for_provenance(anchor) for anchor in anchors]
            if any(record is None for record in resolved_records):
                continue
            unique_records = {id(record): record for record in resolved_records if record is not None}
            if len(unique_records) != 1:
                continue
            record = next(iter(unique_records.values()))
            if record.filename in primary_documents:
                continue
            description = self._declaration_fact_value_text(goods_line.description)
            quantity = self._declaration_fact_value_text(goods_line.quantity)
            value = self._declaration_fact_value_text(goods_line.value)
            if not description or not (quantity or value):
                continue
            document = self._supporting_line_document(
                goods_line,
                source_documents={record.filename},
                source_document_types=source_document_types,
            )
            snippets.append(f"Candidate from {document}: {self._declaration_goods_line_summary(goods_line)}")
            if len(snippets) >= 5:
                break
        return self._dedupe_strings(snippets, limit=5, max_len=180)

    def _supporting_store_goods_candidate_snippets(
        self,
        bundle: DocumentBundle,
    ) -> list[str]:
        """Return explicit reviewer-rescue suggestions from the evidence store."""

        snippets: list[str] = []
        for item in bundle.supporting_evidence_store.all_items():
            if item.kind != "goods_candidate" or item.can_create_goods_line:
                continue
            if item.reliability not in {
                SupportingFactReliability.CORROBORATING,
                SupportingFactReliability.REVIEW_ONLY,
            }:
                continue
            value = item.value if isinstance(item.value, dict) else {}
            description = str(value.get("description") or item.excerpt or "").strip()
            if not description:
                continue
            detail_parts = [description]
            quantity = value.get("quantity")
            unit = str(value.get("unit") or "").strip()
            if quantity not in (None, ""):
                detail_parts.append(f"qty {quantity}{(' ' + unit) if unit else ''}")
            allowed_uses = ",".join(use.value for use in item.usable_for) or "none"
            source_label = item.source_document or "supporting document"
            if item.source_document_type is not DocumentType.UNKNOWN:
                source_label = (
                    f"{source_label} ({item.source_document_type.value}; "
                    f"reliability={item.reliability.value}; "
                    f"allowed_uses={allowed_uses})"
                )
            snippets.append(f"Candidate from {source_label}: {' | '.join(detail_parts)}")
            if len(snippets) >= 5:
                break
        return snippets

    def _supporting_line_document(
        self,
        line: object,
        *,
        source_documents: set[str],
        source_document_types: dict[str, DocumentType],
    ) -> str:
        """Return a compact non-primary source label for a rescue candidate."""

        for document in sorted(source_documents):
            document_type = source_document_types.get(document)
            if document_type and document_type != DocumentType.COMMERCIAL_INVOICE:
                return f"{document} ({document_type.value})"
        if source_documents:
            return sorted(source_documents)[0]
        return "supporting document"

    def _normalized_line_has_declarable_value(self, line: object) -> bool:
        """Return whether a normalized line is safe to send to decisions."""

        description = str(getattr(line, "description", "") or "").strip()
        quantity = getattr(line, "quantity", None)
        value = str(getattr(line, "value", "") or "").strip()
        return bool(description and (quantity is not None or value))

    def _normalized_line_summary(self, line: object, *, include_value: bool = True) -> str:
        """Return a bounded, reviewer-facing normalized-line summary."""

        parts = [str(getattr(line, "description", "") or "").strip()]
        quantity = getattr(line, "quantity", None)
        unit = str(getattr(line, "unit", "") or "").strip()
        if quantity is not None:
            parts.append(f"qty {quantity:g}{(' ' + unit) if unit else ''}")
        value = str(getattr(line, "value", "") or "").strip()
        currency = str(getattr(line, "currency", "") or "").strip()
        if include_value and value:
            parts.append(f"value {value}{(' ' + currency) if currency else ''}")
        return " | ".join(part for part in parts if part)[:180]

    def _primary_invoice_value_and_currency_known(
        self,
        bundle: DocumentBundle,
        *,
        primary_documents: set[str],
    ) -> bool:
        """Return whether primary invoice value and currency are both evidenced."""

        invoice = bundle.declaration_facts.invoice
        amount_facts = [invoice.total_amount, invoice.goods_value]
        amount_known = any(
            self._amount_fact_has_visible_number(fact) and self._fact_has_allowed_source(fact, primary_documents)
            for fact in amount_facts
        )
        currency_known = self._primary_invoice_currency_known(
            bundle,
            primary_documents=primary_documents,
            amount_facts=amount_facts,
        )
        return amount_known and currency_known

    def _amount_fact_has_visible_number(self, fact: DeclarationFact | None) -> bool:
        """Return whether an amount fact contains a parseable or visible amount."""

        if self._decimal_from_fact(fact) is not None:
            return True
        text = self._fact_text(fact)
        return bool(text and any(character.isdigit() for character in text))

    def _primary_invoice_currency_known(
        self,
        bundle: DocumentBundle,
        *,
        primary_documents: set[str],
        amount_facts: list[DeclarationFact | None],
    ) -> bool:
        """Return whether transaction currency is evidenced by primary facts."""

        currency_fact = bundle.declaration_facts.currencies.transaction_currency
        if self._fact_text(currency_fact) and self._fact_has_allowed_source(
            currency_fact,
            primary_documents,
        ):
            return True
        for amount_fact in amount_facts:
            if not self._fact_has_allowed_source(amount_fact, primary_documents):
                continue
            currency = self._currency_from_amount_fact(amount_fact)
            if currency:
                return True
        for line in bundle.declaration_facts.goods.lines:
            if not self._line_has_allowed_source(line, primary_documents):
                continue
            if self._fact_text(line.currency):
                return True
        return False

    def _currency_from_amount_fact(self, fact: DeclarationFact | None) -> str:
        """Return a currency token embedded in an amount fact, when present."""

        if fact is None or not isinstance(fact.value, dict):
            return ""
        for key in ("currency", "currency_code", "code"):
            value = fact.value.get(key)
            if value:
                return str(value).strip().upper()
        return ""

    def _primary_invoice_has_goods_value_table(self, bundle: DocumentBundle) -> bool:
        """Return whether selected primary scope has goods and value evidence."""

        primary_documents = set(bundle.primary_invoice_scope_documents(include_adjustments=False))
        if bundle.primary_goods_document:
            primary_documents.add(bundle.primary_goods_document)
        if not primary_documents:
            return False
        for goods_line in bundle.declaration_facts.goods.lines:
            if goods_line.description is None:
                continue
            if goods_line.value is None and goods_line.quantity is None:
                continue
            if self._line_has_allowed_source(goods_line, primary_documents):
                return True
        invoice = bundle.declaration_facts.invoice
        has_invoice_value = any(
            self._fact_has_allowed_source(fact, primary_documents)
            for fact in (invoice.goods_value, invoice.total_amount)
        )
        has_goods_candidate = any(
            any(provenance.source_document in primary_documents for provenance in candidate.provenance)
            for candidate in (bundle.merged_goods_candidates or bundle.goods_candidates)
        )
        return has_invoice_value or has_goods_candidate

    def _line_has_allowed_source(
        self,
        goods_line: DeclarationGoodsLine,
        primary_documents: set[str],
    ) -> bool:
        """Return whether a goods line is anchored to the selected invoice."""

        source_documents = {
            anchor.source_document for fact in goods_line.facts() for anchor in fact.anchors if anchor.source_document
        }
        return not source_documents or _document_references_overlap(
            source_documents,
            primary_documents,
        )

    def _fact_has_allowed_source(
        self,
        fact: DeclarationFact | None,
        primary_documents: set[str],
    ) -> bool:
        """Return whether a fact is anchored to the selected invoice."""

        if fact is None:
            return False
        source_documents = {anchor.source_document for anchor in fact.anchors if anchor.source_document}
        return not source_documents or _document_references_overlap(
            source_documents,
            primary_documents,
        )

    def _triage_disagreement_issues(self, records: list[DocumentRecord]) -> list[DocumentValidationIssue]:
        """Return review issues for material triage disagreements."""

        issues: list[DocumentValidationIssue] = []
        for index, record in enumerate(records, 1):
            if record.reviewer_confirmed:
                continue
            material_audits = [audit for audit in record.triage_audits if self._is_material_triage_audit(audit)]
            if material_audits:
                scope = self._dedupe_strings(
                    [disagreement for audit in material_audits for disagreement in audit.disagreement_scope],
                    limit=5,
                )
            elif record.triage_audits:
                continue
            else:
                scope = self._material_fallback_scope(record.triage_disagreement_scope)

            if not scope:
                continue

            issues.append(
                DocumentValidationIssue(
                    issue_id=self._triage_disagreement_issue_id(record, index),
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key="document.triage",
                    document=record.filename,
                    page_range=list(record.page_range),
                    message=self._triage_disagreement_message(
                        scope=scope,
                        material_audits=material_audits,
                    ),
                    evidence_snippets=self._triage_disagreement_evidence(
                        record,
                        material_audits,
                    ),
                    suggested_action=("Confirm the document type and role before relying on extracted fields."),
                )
            )
        return issues

    def _is_material_triage_audit(self, audit: TriageDecisionAudit) -> bool:
        """Return whether a triage audit should become a review issue."""

        if audit.llm is None or not audit.disagreement_scope:
            return False
        return (
            self._MATERIAL_TRIAGE_FINAL_REASON in audit.final_decision_reason
            or self._MATERIAL_TRIAGE_MISSING_SIGNAL in audit.final.missing_signals
        )

    def _material_fallback_scope(self, scope: list[str]) -> list[str]:
        """Return material legacy disagreement dimensions."""

        return [
            value for value in self._dedupe_strings(scope, limit=5) if value in self._MATERIAL_TRIAGE_FALLBACK_SCOPES
        ]

    def _triage_disagreement_issue_id(
        self,
        record: DocumentRecord,
        index: int,
    ) -> str:
        """Return a stable issue ID for one triage disagreement."""

        source_id = record.filename or record.segment_id or f"document-{index}"
        return f"triage_disagreement:{source_id}"

    def _triage_disagreement_message(
        self,
        *,
        scope: list[str],
        material_audits: list[TriageDecisionAudit],
    ) -> str:
        """Return a reviewer-facing triage disagreement message."""

        scope_text = self._triage_scope_text(scope)
        comparisons = [
            (f"{self._triage_decision_label(audit.deterministic)} vs {self._triage_decision_label(audit.llm)}")
            for audit in material_audits[:2]
            if audit.llm is not None
        ]
        if comparisons:
            return (
                "Document triage needs review before extraction because automated "
                f"triage passes disagree on {scope_text}: {'; '.join(comparisons)}."
            )
        return (
            "Document triage needs review before extraction because stored triage "
            f"metadata shows disagreement on {scope_text}."
        )

    def _triage_disagreement_evidence(
        self,
        record: DocumentRecord,
        material_audits: list[TriageDecisionAudit],
    ) -> list[str]:
        """Return bounded evidence snippets for a triage disagreement issue."""

        snippets: list[str] = []
        for audit in material_audits:
            snippets.extend(audit.deterministic.evidence_snippets)
            if audit.llm is not None:
                snippets.extend(audit.llm.evidence_snippets)
            snippets.extend(audit.final.evidence_snippets)
        if not snippets:
            snippets.extend(provenance.excerpt for provenance in record.provenance if provenance.excerpt)
        if not snippets and record.title:
            snippets.append(record.title)
        return self._dedupe_strings(snippets, limit=5)

    def _triage_scope_text(self, scope: list[str]) -> str:
        """Return a compact human-readable scope label."""

        labels = [self._TRIAGE_SCOPE_LABELS.get(value, value.replace("_", " ")) for value in scope]
        if not labels:
            return "document type or role"
        if len(labels) == 1:
            return labels[0]
        if len(labels) == 2:
            return f"{labels[0]} and {labels[1]}"
        return f"{', '.join(labels[:-1])}, and {labels[-1]}"

    @staticmethod
    def _triage_decision_label(decision: DocumentTriageDecision | None) -> str:
        """Return type and role label for a triage decision."""

        if decision is None:
            return "no LLM decision"
        return f"{decision.document_type.value} / {decision.role.value}"

    def _ocr_quality_issues(self, records: list[DocumentRecord]) -> list[DocumentValidationIssue]:
        """Return OCR quality review issues."""

        issues: list[DocumentValidationIssue] = []
        for record in records:
            if record.page_source_summary in {
                "mistral_ocr",
                "ocr",
                "hybrid",
                "review_override",
                "mixed",
                "manual",
                "unsupported",
            }:
                issues.append(
                    DocumentValidationIssue(
                        issue_id=f"ocr_routing_review:{record.filename}",
                        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                        field_key="ocr.routing",
                        document=record.filename,
                        page_range=list(record.page_range),
                        message="This segment uses scanned, mixed, or manual OCR routing and needs reviewer confirmation.",
                        evidence_snippets=[record.page_source_summary],
                        suggested_action="Review the PDF page and extracted text for this segment.",
                    )
                )
            for index, warning in enumerate(record.quality_warnings, 1):
                issues.append(
                    DocumentValidationIssue(
                        issue_id=f"ocr_quality:{record.filename}:{index}",
                        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                        field_key="ocr.quality",
                        document=record.filename,
                        page_range=list(record.page_range),
                        message=warning,
                        suggested_action="Confirm or correct the OCR text before processing.",
                    )
                )
        return issues

    def _bundle_conflict_issues(self, bundle: DocumentBundle) -> list[DocumentValidationIssue]:
        """Return issues from reconciler conflicts and missing facts."""

        issues: list[DocumentValidationIssue] = []
        for index, conflict in enumerate(bundle.conflicts, 1):
            provenance = conflict.provenance[0] if conflict.provenance else None
            issues.append(
                DocumentValidationIssue(
                    issue_id=f"bundle_conflict:{index}",
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key=conflict.field_key,
                    document=provenance.source_document if provenance else "",
                    page_range=[provenance.page_number] if provenance and provenance.page_number else [],
                    message=conflict.explanation or f"Conflicting values for {conflict.field_key}.",
                    evidence_snippets=conflict.values[:3],
                    suggested_action="Review conflicting source documents and confirm the correct value.",
                )
            )
        for index, missing in enumerate(bundle.missing_information, 1):
            if not self._is_stable_missing_field_key(missing):
                continue
            issues.append(
                DocumentValidationIssue(
                    issue_id=f"missing_information:{index}",
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key=missing,
                    message=f"Missing or ambiguous information: {missing.replace('_', ' ')}.",
                    suggested_action="Fill or confirm this field in the review panel where available.",
                )
            )
        pending_requests = [
            request for request in bundle.confirmation_requests if request.status == "pending"
        ]
        for index, request in enumerate(pending_requests, 1):
            evidence_options = self._confirmation_evidence_options(request)
            if not evidence_options:
                # Excluded candidates may not appear in canonical facts.
                for fact_index, fact in enumerate(bundle.declaration_facts.all_facts()):
                    if fact.key == request.field_key and str(fact.value).strip() == str(request.proposed_value).strip():
                        evidence_options.extend(option.model_copy(update={"option_id": f"{option.option_id}:f{fact_index}"})
                            for option in self._confirmation_evidence_options(
                                request.model_copy(update={"evidence": [fact.to_evidence_fact()]})))
            sources = {(o.document, tuple(o.page_range)) for o in evidence_options}
            source_document, source_pages = next(iter(sources)) if len(sources) == 1 else ("", [])
            issues.append(
                DocumentValidationIssue(
                    issue_id=(
                        request.confirmation_id
                        if request.confirmation_id.startswith("invoice_arithmetic:")
                        else f"confirmation_required:{index}"
                    ),
                    severity=(
                        DocumentValidationSeverity.BLOCKING
                        if request.required
                        else DocumentValidationSeverity.REVIEW_REQUIRED
                    ),
                    field_key=request.field_key,
                    document=source_document,
                    page_range=source_pages,
                    message=request.question,
                    confirmation_id=request.confirmation_id,
                    confirmation_reason=request.reason,
                    evidence_snippets=[str(request.proposed_value)] if request.proposed_value not in (None, "") else [],
                    evidence_options=evidence_options,
                    suggested_action="Confirm or reject the proposed value before processing.",
                )
            )
        return issues

    @staticmethod
    def _is_stable_missing_field_key(value: str) -> bool:
        """Return whether a legacy missing-information value is a machine field key."""

        return bool(re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)*", value.strip()))

    @staticmethod
    def _confirmation_evidence_options(request: object) -> list[DocumentValidationEvidenceOption]:
        """Build selectable choices only from structured source-bound evidence."""

        options: list[DocumentValidationEvidenceOption] = []
        for evidence_index, evidence in enumerate(getattr(request, "evidence", []), 1):
            for provenance_index, provenance in enumerate(evidence.provenance, 1):
                document = provenance.source_document or provenance.source_document_id
                observation_ids = sorted(
                    {*evidence.observation_ids, *provenance.observation_ids}
                )
                if not document:
                    continue
                options.append(
                    DocumentValidationEvidenceOption(
                        option_id=(
                            f"{request.confirmation_id}:e{evidence_index}:p{provenance_index}"
                        ),
                        value=evidence.value,
                        document=document,
                        page_range=(
                            [provenance.page_number]
                            if provenance.page_number is not None
                            else []
                        ),
                        field_key=evidence.key or request.field_key,
                        observation_ids=observation_ids,
                        safe_excerpt=provenance.excerpt[:500],
                    )
                )
        return options

    @staticmethod
    def _confirmation_request_source(
        bundle: DocumentBundle,
        *,
        field_key: str,
        proposed_value: object,
    ) -> tuple[str, list[int]]:
        """Return the source anchor for a proposed canonical confirmation value."""

        target_key = field_key.strip().casefold()
        target_leaf = target_key.rsplit(".", 1)[-1]
        proposed_text = str(proposed_value).strip()
        for fact in bundle.declaration_facts.all_facts():
            fact_key = fact.key.strip().casefold()
            if fact_key != target_key and not fact_key.endswith(f".{target_leaf}"):
                continue
            if proposed_text and str(fact.value).strip() != proposed_text:
                continue
            anchor = next(
                (item for item in fact.anchors if item.source_document),
                None,
            )
            if anchor is None:
                continue
            return (
                anchor.source_document,
                [anchor.page_number] if anchor.page_number is not None else [],
            )
        return "", []

    def _invoice_fact_issues(self, bundle: DocumentBundle) -> list[DocumentValidationIssue]:
        """Return issues for missing material invoice facts."""

        invoice = bundle.declaration_facts.invoice
        parties = bundle.declaration_facts.parties
        checks = [
            ("invoice.invoice_number", invoice.invoice_number, "Invoice number is missing or ambiguous."),
            ("invoice.invoice_date", invoice.invoice_date, "Invoice date is missing or ambiguous."),
            ("party.seller", parties.seller, "Seller party is missing or ambiguous."),
            ("party.buyer", parties.buyer, "Buyer party is missing or ambiguous."),
        ]
        issues: list[DocumentValidationIssue] = []
        for field_key, fact, message in checks:
            if fact is None:
                issues.append(
                    DocumentValidationIssue(
                        issue_id=f"missing_fact:{field_key}",
                        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                        field_key=field_key,
                        message=message,
                        suggested_action="Confirm this value from the primary commercial invoice.",
                    )
                )
        return issues

    def _totals_reconciliation_issues(self, bundle: DocumentBundle) -> list[DocumentValidationIssue]:
        """Return non-waivable exact invoice arithmetic blockers."""

        result = reconcile_fact_amounts(bundle)

        return [
            DocumentValidationIssue(
                issue_id=failure.issue_id,
                severity=DocumentValidationSeverity.BLOCKING,
                field_key="invoice.total_reconciliation",
                message=failure.message,
                evidence_snippets=[
                    f"expected={failure.expected}",
                    f"actual={failure.actual}",
                ],
                suggested_action=(
                    "Correct the source-backed amount or line set and rerun validation; "
                    "this arithmetic blocker cannot be acknowledged."
                ),
            )
            for failure in result.failures
        ]

    def _invoice_extraction_approval_issues(
        self,
        bundle: DocumentBundle,
    ) -> list[DocumentValidationIssue]:
        """Return fail-closed approval issues from canonical row extraction."""

        extraction = bundle.invoice_line_extraction
        document = bundle.primary_goods_document or extraction.document_id
        if extraction.status is ExtractionRunStatus.NOT_CHECKED:
            return [
                DocumentValidationIssue(
                    issue_id="invoice_line_extraction_not_checked",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="goods.line_items",
                    document=document,
                    message="Primary-invoice row extraction has not been run.",
                    suggested_action="Run invoice-row extraction and coverage validation before approval.",
                )
            ]
        if extraction.status is ExtractionRunStatus.FAILED:
            return [
                DocumentValidationIssue(
                    issue_id="invoice_line_extraction_failed",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="goods.line_items",
                    document=document,
                    message="Primary-invoice row extraction failed for this revision.",
                    suggested_action="Retry extraction or enter source-anchored reviewed rows.",
                )
            ]

        issues: list[DocumentValidationIssue] = []
        if not extraction.coverage_invariants_passed or extraction.status is not ExtractionRunStatus.COMPLETE:
            issues.append(
                DocumentValidationIssue(
                    issue_id="invoice_line_coverage_incomplete",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="goods.line_items",
                    document=document,
                    message="Primary-invoice row coverage is incomplete or unresolved.",
                    evidence_snippets=list(dict.fromkeys(extraction.unresolved_gaps))[:6],
                    suggested_action="Resolve every source-row disposition and reconcile invoice totals.",
                )
            )
        disputed = [
            candidate.candidate_id
            for candidate in extraction.candidates
            if candidate.verification_status
            in {
                FieldVerificationVerdict.DISPUTED,
                FieldVerificationVerdict.MISSING,
                FieldVerificationVerdict.AMBIGUOUS,
            }
        ]
        if disputed:
            issues.append(
                DocumentValidationIssue(
                    issue_id="invoice_material_verifier_dispute",
                    severity=DocumentValidationSeverity.BLOCKING,
                    field_key="goods.line_items",
                    document=document,
                    message="Material invoice-row verifier outcomes remain disputed or ambiguous.",
                    evidence_snippets=disputed[:6],
                    suggested_action="Resolve the cited material fields against their source rows.",
                )
            )
        return issues

    def _origin_consistency_issues(self, bundle: DocumentBundle) -> list[DocumentValidationIssue]:
        """Return origin country consistency issues."""

        issues: list[DocumentValidationIssue] = []
        shipment_origin = self._fact_text(bundle.declaration_facts.countries.origin_country)
        line_origins = {
            self._fact_text(line.origin_country)
            for line in bundle.declaration_facts.goods.lines
            if self._fact_text(line.origin_country)
        }
        if shipment_origin and line_origins and any(origin != shipment_origin for origin in line_origins):
            issues.append(
                DocumentValidationIssue(
                    issue_id="origin_country_mismatch",
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key="country.origin_country",
                    message="Origin country evidence conflicts between shipment and goods lines.",
                    evidence_snippets=[shipment_origin, *sorted(line_origins)[:3]],
                    suggested_action="Review origin certificate and invoice line origin before using origin evidence.",
                )
            )
        return issues

    def _certificate_completeness_issues(self, records: list[DocumentRecord]) -> list[DocumentValidationIssue]:
        """Return certificate-style document completeness issues."""

        issues: list[DocumentValidationIssue] = []
        seen_documents: set[str] = set()
        for record in records:
            if record.document_type not in self._CERTIFICATE_TYPES:
                continue
            document_key = record.filename or record.segment_id or record.title
            if document_key in seen_documents:
                continue
            snippet_text = " ".join(
                fact.provenance[0].excerpt for fact in record.facts if fact.provenance and fact.provenance[0].excerpt
            ).casefold()
            if not snippet_text.strip():
                continue
            seen_documents.add(document_key)
            missing_markers = []
            if not any(marker in snippet_text for marker in ("date", "dated", "дата", "datum", "fecha")):
                missing_markers.append("date")
            if not any(marker in snippet_text for marker in ("signature", "signed", "stamp", "seal", "подпис", "печ")):
                missing_markers.append("signature/stamp")
            if missing_markers:
                issues.append(
                    DocumentValidationIssue(
                        issue_id=f"certificate_markers_missing:{record.filename}",
                        severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                        field_key="origin.certificate_completeness",
                        document=record.filename,
                        page_range=list(record.page_range),
                        message=(
                            "Certificate-style document may be missing visible "
                            + " and ".join(missing_markers)
                            + " markers."
                        ),
                        suggested_action="Open the source page and confirm certificate date, signature, and stamp.",
                    )
                )
        return issues

    def _certificate_goods_coverage_issues(
        self,
        bundle: DocumentBundle,
    ) -> list[DocumentValidationIssue]:
        """Return conservative row-coverage and country-conflict questions."""

        certificate_records = [
            record
            for record in bundle.documents
            if record.document_type == DocumentType.CERTIFICATE_OF_ORIGIN
        ]
        certificate_rows = bundle.declaration_facts.certificate_goods_rows
        invoice_lines = bundle.declaration_facts.goods.lines
        if not certificate_records or not invoice_lines:
            return []

        record = certificate_records[0]
        certificate_facts = [
            *bundle.declaration_facts.all_facts(),
            *bundle.declaration_facts.alternatives,
        ]
        has_certificate_evidence = bool(certificate_rows) or any(
            fact.key.startswith("certificate.")
            or (
                fact.key == "country.origin_country"
                and any(
                    anchor.source_document_id == record.document_id
                    or anchor.source_document == record.filename
                    for anchor in fact.anchors
                )
            )
            for fact in certificate_facts
        )
        if not has_certificate_evidence:
            return []
        stable_document_key = record.document_id or record.segment_id or "certificate-of-origin"
        matches_by_row = [
            [
                index
                for index, line in enumerate(invoice_lines)
                if self._certificate_row_matches_invoice_line(row, line)
            ]
            for row in certificate_rows
        ]
        uniquely_covered = {
            matches[0]
            for matches in matches_by_row
            if len(matches) == 1
        }
        ambiguous_rows = sum(len(matches) != 1 for matches in matches_by_row)
        issues: list[DocumentValidationIssue] = []
        if len(uniquely_covered) != len(invoice_lines) or ambiguous_rows:
            issues.append(
                DocumentValidationIssue(
                    issue_id=f"certificate_goods_row_coverage:{stable_document_key}",
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key="certificate.goods_rows",
                    document=record.filename,
                    page_range=list(record.page_range),
                    message=(
                        "Certificate goods rows uniquely cover "
                        f"{len(uniquely_covered)} of {len(invoice_lines)} invoice rows; "
                        "remaining or ambiguous coverage needs reviewer linkage."
                    ),
                    evidence_snippets=[
                        row.description[:160]
                        for row, matches in zip(certificate_rows, matches_by_row, strict=True)
                        if len(matches) != 1
                    ][:3],
                    suggested_action=(
                        "Link each certificate goods row to the matching invoice row, "
                        "or add the missing certificate row before relying on row-level origin."
                    ),
                )
            )

        shipment_origin = normalize_country_code(
            self._fact_text(bundle.declaration_facts.countries.origin_country)
        )
        row_origins = {
            normalized
            for row in certificate_rows
            if (normalized := normalize_country_code(row.origin_country or ""))
        }
        if (shipment_origin and any(origin != shipment_origin for origin in row_origins)) or len(row_origins) > 1:
            issues.append(
                DocumentValidationIssue(
                    issue_id=f"certificate_origin_country_conflict:{stable_document_key}",
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key="country.origin_country",
                    document=record.filename,
                    page_range=list(record.page_range),
                    message=(
                        "Certificate header and goods-row origin countries conflict; "
                        "the certificate remains evidence that needs review."
                    ),
                    evidence_snippets=[
                        value
                        for value in [shipment_origin, *sorted(row_origins)]
                        if value
                    ][:4],
                    suggested_action=(
                        "Open the certificate anchors and confirm the production country "
                        "for each linked invoice row."
                    ),
                )
            )
        return issues

    def _certificate_row_matches_invoice_line(
        self,
        row: object,
        line: DeclarationGoodsLine,
    ) -> bool:
        """Return whether exact row identity signals match one invoice line."""

        row_description = self._normalized_certificate_description(
            str(getattr(row, "description", "") or "")
        )
        line_description = self._normalized_certificate_description(
            self._fact_text(line.description)
        )
        if not row_description or row_description != line_description:
            return False
        row_quantity = getattr(row, "quantity", None)
        if row_quantity is not None:
            line_quantity = self._decimal_from_fact(line.quantity)
            if line_quantity is None or Decimal(str(row_quantity)) != line_quantity:
                return False
        row_unit = " ".join(str(getattr(row, "unit", "") or "").split()).casefold()
        line_unit = " ".join(self._fact_text(line.unit).split()).casefold()
        return not row_unit or row_unit == line_unit

    @staticmethod
    def _normalized_certificate_description(value: str) -> str:
        """Return a punctuation-insensitive exact description key."""

        return "".join(character for character in value.casefold() if character.isalnum())

    def _packet_consistency_issues(
        self,
        bundle: DocumentBundle,
        *,
        packet_consistency_report: PacketConsistencyReport | None = None,
    ) -> list[DocumentValidationIssue]:
        """Return packet consistency issues mapped into validation issues."""

        consistency_report = packet_consistency_report or PacketConsistencyReviewer().review(bundle)
        return [
            self._packet_consistency_issue_to_validation_issue(issue)
            for issue in consistency_report.issues
            if issue.materiality == PacketIssueMateriality.MATERIAL
        ]

    def _packet_consistency_issue_to_validation_issue(
        self,
        issue: PacketConsistencyIssue,
    ) -> DocumentValidationIssue:
        """Map a packet consistency issue into the validation report contract."""

        source_reference = issue.source_references[0] if issue.source_references else None
        document = (
            issue.affected_documents[0]
            if issue.affected_documents
            else source_reference.source_document
            if source_reference is not None
            else ""
        )
        field_key = (
            issue.field_keys[0]
            if issue.field_keys
            else source_reference.field_key
            if source_reference is not None and source_reference.field_key
            else "packet.consistency"
        )
        return DocumentValidationIssue(
            issue_id=f"packet_consistency:{issue.issue_id}",
            severity=self._packet_consistency_severity(issue.severity),
            field_key=field_key,
            document=document,
            page_range=list(source_reference.page_range) if source_reference else [],
            message=issue.explanation,
            evidence_snippets=list(issue.evidence_snippets),
            suggested_action=issue.suggested_action,
        )

    def _packet_consistency_severity(
        self,
        severity: PacketConsistencySeverity,
    ) -> DocumentValidationSeverity:
        """Return validation severity equivalent to packet consistency severity."""

        return DocumentValidationSeverity(severity.value)

    def _report_from_issues(
        self,
        issues: list[DocumentValidationIssue],
        *,
        document_checklist: PacketDocumentChecklist | None = None,
        fact_resolution: PacketFactResolution | None = None,
    ) -> DocumentValidationReport:
        """Build aggregate report fields from issues."""

        blocking = sum(1 for issue in issues if issue.severity is DocumentValidationSeverity.BLOCKING)
        review = sum(1 for issue in issues if issue.severity is DocumentValidationSeverity.REVIEW_REQUIRED)
        if blocking:
            status = DocumentValidationStatus.BLOCKED
        elif review:
            status = DocumentValidationStatus.REVIEW_REQUIRED
        else:
            status = DocumentValidationStatus.PASS
        return DocumentValidationReport(
            status=status,
            issues=issues,
            blocking_issue_count=blocking,
            review_issue_count=review,
            can_process=blocking == 0,
            requires_primary_invoice_confirmation=any(
                issue.issue_id in {"missing_primary_goods_invoice", "multiple_primary_goods_invoices"}
                or issue.issue_id.startswith("invalid_primary_type:")
                or issue.issue_id.startswith("invalid_primary_selection:")
                for issue in issues
            ),
            document_checklist=document_checklist or PacketDocumentChecklist(),
            fact_resolution=fact_resolution,
        )

    def _decimal_from_fact(self, fact: DeclarationFact | None) -> Decimal | None:
        """Return decimal amount from declaration fact when parseable."""

        if fact is None or fact.value in (None, ""):
            return None
        value = fact.value
        if isinstance(value, dict):
            value = value.get("amount") or value.get("value")
        try:
            return Decimal(str(value).replace(",", "."))
        except (InvalidOperation, TypeError, ValueError):
            return None

    def _fact_text(self, fact: DeclarationFact | None) -> str:
        """Return normalized display value from a fact."""

        if fact is None or fact.value in (None, ""):
            return ""
        value = fact.value
        if isinstance(value, dict):
            for key in ("country", "value", "name", "code"):
                if value.get(key):
                    return str(value[key]).strip().casefold()
            return ""
        return str(value).strip().casefold()

    @staticmethod
    def _dedupe_strings(
        values: list[str],
        *,
        limit: int,
        max_len: int = 240,
    ) -> list[str]:
        """Return normalized, deduplicated strings in source order."""

        deduped: list[str] = []
        seen: set[str] = set()
        for value in values:
            cleaned = " ".join(str(value or "").split())[:max_len]
            key = cleaned.casefold()
            if cleaned and key not in seen:
                deduped.append(cleaned)
                seen.add(key)
            if len(deduped) >= limit:
                break
        return deduped
