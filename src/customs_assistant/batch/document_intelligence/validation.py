"""Central validation for reconciled batch document bundles."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from enum import StrEnum

from pydantic import BaseModel, Field

from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DocumentBundle,
    DocumentRecord,
    DocumentRole,
    DocumentType,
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
    """

    status: DocumentValidationStatus = DocumentValidationStatus.PASS
    issues: list[DocumentValidationIssue] = Field(default_factory=list)
    blocking_issue_count: int = Field(default=0, ge=0)
    review_issue_count: int = Field(default=0, ge=0)
    can_process: bool = True
    requires_primary_invoice_confirmation: bool = False


class DocumentValidationEngine:
    """Validate reconciled document bundles before batch extraction."""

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

    def validate(self, bundle: DocumentBundle) -> DocumentValidationReport:
        """Validate a document bundle.

        Args:
            bundle: Reconciled shipment document bundle.

        Returns:
            Typed validation report.

        Raises:
            None.
        """

        issues: list[DocumentValidationIssue] = []
        issues.extend(self._primary_invoice_issues(bundle))
        issues.extend(self._ocr_quality_issues(bundle.documents))
        issues.extend(self._bundle_conflict_issues(bundle))
        issues.extend(self._invoice_fact_issues(bundle))
        issues.extend(self._totals_reconciliation_issues(bundle))
        issues.extend(self._origin_consistency_issues(bundle))
        issues.extend(self._certificate_completeness_issues(bundle.documents))
        return self._report_from_issues(issues)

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
        for record in records:
            if record.document_type not in self._CERTIFICATE_TYPES:
                continue
            snippet_text = " ".join(
                fact.provenance[0].excerpt
                for fact in record.facts
                if fact.provenance and fact.provenance[0].excerpt
            ).casefold()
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

    def _report_from_issues(self, issues: list[DocumentValidationIssue]) -> DocumentValidationReport:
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
