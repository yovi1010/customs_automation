"""Central validation for reconciled batch document bundles."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentTriageDecision,
    DocumentType,
    PacketDocumentChecklist,
    PacketDocumentChecklistItem,
    PacketDocumentChecklistStatus,
    TriageDecisionAudit,
)
from customs_assistant.batch.document_intelligence.packet_consistency import (
    PacketConsistencyIssue,
    PacketConsistencyReport,
    PacketConsistencyReviewer,
    PacketConsistencySeverity,
)

if TYPE_CHECKING:
    from collections.abc import Iterable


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
    suggested_action: str = ""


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
    document_checklist: PacketDocumentChecklist = Field(
        default_factory=PacketDocumentChecklist
    )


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
    ),
}
_MISSING_DOCUMENT_ACTIONS: dict[str, str] = {
    "commercial_invoice": (
        "Upload or identify the seller-to-buyer goods commercial invoice before processing."
    ),
    "origin_proof": (
        "Upload or mark the expected origin proof, or record why it is not required for this packet."
    ),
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
                suggested_action=(
                    "No packet-specific expectation has been configured for this document family."
                ),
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
        primary_filename = (bundle.primary_goods_document or "").strip()
        if primary_filename:
            selected_primary = [
                record
                for record in records
                if (record.filename or "").strip() == primary_filename
                and record.document_type == DocumentType.COMMERCIAL_INVOICE
                and record.role == DocumentRole.PRIMARY_GOODS_INVOICE
            ]
            if selected_primary:
                return selected_primary
        primary_invoice_records = [
            record
            for record in records
            if record.document_type == DocumentType.COMMERCIAL_INVOICE
            and record.role == DocumentRole.PRIMARY_GOODS_INVOICE
        ]
        if primary_invoice_records:
            return sorted(
                primary_invoice_records,
                key=lambda record: (
                    (record.filename or "").casefold(),
                    tuple(record.page_range),
                    record.segment_id,
                ),
            )

    document_types = set(_PACKET_DOCUMENT_FAMILY_TYPES[key])
    return sorted(
        (
            record
            for record in records
            if record.document_type in document_types
            and record.role != DocumentRole.IGNORE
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
        DocumentType.FREIGHT_INVOICE,
        DocumentType.SERVICE_INVOICE,
        DocumentType.PAYMENT_ORDER,
        DocumentType.CUSTOMS_DECLARATION,
        DocumentType.TEMPORARY_STORAGE_DECLARATION,
        DocumentType.TRANSIT_DECLARATION,
        DocumentType.TRANSIT_ITEM_LIST,
        DocumentType.OTHER,
        DocumentType.UNKNOWN,
    }
    _CERTIFICATE_TYPES = {
        DocumentType.ATR_MOVEMENT_CERTIFICATE,
        DocumentType.CERTIFICATE_OF_ORIGIN,
        DocumentType.NON_MANIPULATION_STATEMENT,
        DocumentType.PROOF_OF_ORIGIN,
        DocumentType.CERTIFICATE,
        DocumentType.INSPECTION_CERTIFICATE,
    }

    def validate(
        self,
        bundle: DocumentBundle,
        *,
        expected_document_keys: Iterable[str] | None = None,
        not_required_document_keys: Iterable[str] | None = None,
        packet_consistency_report: PacketConsistencyReport | None = None,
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

        document_checklist = build_packet_document_checklist(
            bundle,
            expected_document_keys=expected_document_keys,
            not_required_document_keys=not_required_document_keys,
        )
        issues: list[DocumentValidationIssue] = []
        issues.extend(self._primary_invoice_issues(bundle))
        issues.extend(self._triage_disagreement_issues(bundle.documents))
        issues.extend(self._ocr_quality_issues(bundle.documents))
        issues.extend(self._bundle_conflict_issues(bundle))
        issues.extend(self._invoice_fact_issues(bundle))
        issues.extend(self._totals_reconciliation_issues(bundle))
        issues.extend(self._origin_consistency_issues(bundle))
        issues.extend(self._certificate_completeness_issues(bundle.documents))
        if expected_document_keys is not None:
            issues.extend(self._document_checklist_issues(document_checklist))
        issues.extend(
            self._packet_consistency_issues(
                bundle,
                packet_consistency_report=packet_consistency_report,
            )
        )
        return self._report_from_issues(issues, document_checklist=document_checklist)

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
                        message=(
                            f"{item.label} has multiple possible packet documents "
                            "and needs confirmation."
                        ),
                        evidence_snippets=list(item.document_refs),
                        suggested_action=item.suggested_action,
                    )
                )
        return issues

    def _primary_invoice_issues(self, bundle: DocumentBundle) -> list[DocumentValidationIssue]:
        """Return issues for primary goods invoice selection."""

        issues: list[DocumentValidationIssue] = []
        primary_role_records = [
            document
            for document in bundle.documents
            if document.role == DocumentRole.PRIMARY_GOODS_INVOICE
        ]
        commercial_primary_records = [
            document
            for document in primary_role_records
            if document.document_type == DocumentType.COMMERCIAL_INVOICE
        ]
        confirmed_primary_records = [
            document
            for document in commercial_primary_records
            if document.filename == bundle.primary_goods_document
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
                    message="Multiple primary commercial invoice segments are selected.",
                    evidence_snippets=[document.filename for document in commercial_primary_records],
                    suggested_action="Keep one primary invoice and set the others to supporting or ignore.",
                )
            )
        for record in primary_role_records:
            if record.document_type in self._PRIMARY_DISALLOWED_TYPES or record.document_type != DocumentType.COMMERCIAL_INVOICE:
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
        return issues

    def _triage_disagreement_issues(self, records: list[DocumentRecord]) -> list[DocumentValidationIssue]:
        """Return review issues for material triage disagreements."""

        issues: list[DocumentValidationIssue] = []
        for index, record in enumerate(records, 1):
            material_audits = [
                audit
                for audit in record.triage_audits
                if self._is_material_triage_audit(audit)
            ]
            if material_audits:
                scope = self._dedupe_strings(
                    [
                        disagreement
                        for audit in material_audits
                        for disagreement in audit.disagreement_scope
                    ],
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
                    suggested_action=(
                        "Confirm the document type and role before relying on extracted fields."
                    ),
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
            value
            for value in self._dedupe_strings(scope, limit=5)
            if value in self._MATERIAL_TRIAGE_FALLBACK_SCOPES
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
            (
                f"{self._triage_decision_label(audit.deterministic)} vs "
                f"{self._triage_decision_label(audit.llm)}"
            )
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
            snippets.extend(
                provenance.excerpt
                for provenance in record.provenance
                if provenance.excerpt
            )
        if not snippets and record.title:
            snippets.append(record.title)
        return self._dedupe_strings(snippets, limit=5)

    def _triage_scope_text(self, scope: list[str]) -> str:
        """Return a compact human-readable scope label."""

        labels = [
            self._TRIAGE_SCOPE_LABELS.get(value, value.replace("_", " "))
            for value in scope
        ]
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
            if record.page_source_summary in {"mistral_ocr", "mixed", "manual", "unsupported"}:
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
            issues.append(
                DocumentValidationIssue(
                    issue_id=f"missing_information:{index}",
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key=missing,
                    message=f"Missing or ambiguous information: {missing.replace('_', ' ')}.",
                    suggested_action="Fill or confirm this field in the review panel where available.",
                )
            )
        for index, request in enumerate(bundle.confirmation_requests, 1):
            issues.append(
                DocumentValidationIssue(
                    issue_id=f"confirmation_required:{index}",
                    severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                    field_key=request.field_key,
                    message=request.question,
                    evidence_snippets=[str(request.proposed_value)] if request.proposed_value not in (None, "") else [],
                    suggested_action="Confirm or reject the proposed value before processing.",
                )
            )
        return issues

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
        """Return invoice total reconciliation issues."""

        invoice = bundle.declaration_facts.invoice
        goods_value = self._decimal_from_fact(invoice.goods_value)
        total_amount = self._decimal_from_fact(invoice.total_amount)
        if goods_value is None or total_amount is None:
            return []
        difference = abs(total_amount - goods_value)
        tolerance = max(Decimal("1.00"), abs(total_amount) * Decimal("0.02"))
        if difference <= tolerance:
            return []
        return [
            DocumentValidationIssue(
                issue_id="invoice_total_mismatch",
                severity=DocumentValidationSeverity.REVIEW_REQUIRED,
                field_key="invoice.total_amount",
                message="Invoice total does not reconcile with extracted goods line values.",
                evidence_snippets=[f"goods={goods_value}", f"total={total_amount}"],
                suggested_action="Review goods lines, tax, freight, and total fields.",
            )
        ]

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
                fact.provenance[0].excerpt
                for fact in record.facts
                if fact.provenance and fact.provenance[0].excerpt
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

    def _packet_consistency_issues(
        self,
        bundle: DocumentBundle,
        *,
        packet_consistency_report: PacketConsistencyReport | None = None,
    ) -> list[DocumentValidationIssue]:
        """Return packet consistency issues mapped into validation issues."""

        consistency_report = packet_consistency_report or PacketConsistencyReviewer().review(
            bundle
        )
        return [
            self._packet_consistency_issue_to_validation_issue(issue)
            for issue in consistency_report.issues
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
                for issue in issues
            ),
            document_checklist=document_checklist or PacketDocumentChecklist(),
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
