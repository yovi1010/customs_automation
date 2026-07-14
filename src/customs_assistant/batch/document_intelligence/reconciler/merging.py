# ruff: noqa
"""Shipment-level merge and primary document selection helpers."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from customs_assistant.batch.document_intelligence.entity_graph import (
    EntityGraphLink,
    EntityLinkObservation,
    LinkDecision,
)

from customs_assistant.batch.document_intelligence.conflicts import normalize_conflict_value
from customs_assistant.batch.document_intelligence.merging import (
    merge_declaration_fact_candidates,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DeclarationFactBundle,
    DeclarationFactCategory,
    DeclarationGoodsLine,
    DeclarationMissingSourceWarning,
    DeclarationSourceAnchor,
    DocumentBundle,
    DocumentEvidenceUse,
    DocumentInput,
    DocumentLinkApplicability,
    DocumentLinkScope,
    DocumentShipmentLinkage,
    DocumentOriginEvidence,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
    PackageContainerRow,
    PrimaryInvoiceScope,
    PrimaryInvoiceScopeSegment,
    SupportingDocumentEvidenceItem,
    SupportingDocumentEvidenceStore,
    SupportingFactReliability,
    TransportEvidence,
    ValuationEvidence,
    document_evidence_uses,
    document_fact_reliability,
    document_evidence_strength_for_field,
    document_field_evidence_uses,
    document_legal_function,
    document_source_reliability_for_field,
    supporting_evidence_bucket_for_field,
)
from customs_assistant.batch.document_intelligence.source_priority import (
    source_authority_for_field,
)
from customs_assistant.batch.document_intelligence.signal_dictionaries import (
    PartyRoleName,
    combined_aliases,
    group_aliases,
    line_item_aliases,
    match_any_signal,
    match_trade_token,
    normalize_language_codes,
    party_aliases,
)
from customs_assistant.batch.language_detection import (
    DocumentLanguageContext,
    detect_document_languages,
)
from customs_assistant.batch.text_normalization import normalize_ocr_text
from customs_assistant.batch.trade_dates import (
    TradeDocumentDateParseResult,
    TradeDocumentDateStatus,
    parse_trade_document_date,
)
from customs_assistant.core.config import get_config
from customs_assistant.core.models import (
    ConfirmationRequest,
    EvidenceConflict,
    EvidenceFact,
    EvidenceProvenance,
)
from customs_assistant.observability import record_metric_tag

logger = logging.getLogger(__name__)


class ReconcilerMergingMixin:
    """Mixin for shipment-level merge and primary document selection helpers."""

    _VIN_RE = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b", re.IGNORECASE)
    _REFERENCE_TOKEN_RE = re.compile(r"\b(?=[A-Z0-9/-]*\d)(?=[A-Z0-9/-]*[A-Z])[A-Z0-9][A-Z0-9/-]{4,}\b", re.IGNORECASE)
    _WORD_TOKEN_RE = re.compile(r"[^\W\d_]{4,}", re.UNICODE)
    _PRIMARY_INVOICE_STRONG_SCORE = 6.0
    _OCR_IMAGE_ONLY_RE = re.compile(
        r"\b(?:image\s+only|ocr\s+returned\s+no\s+text|mistral\s+ocr\s+returned\s+no\s+text|requires\s+manual\s+review)\b",
        re.IGNORECASE,
    )
    _QUANTITY_RE = re.compile(
        r"\b(?P<amount>\d+(?:[., ]\d{3})*(?:[.,]\d+)?)\s*"
        r"(?P<unit>kg|kgs|kilogram(?:s)?|kilo|mt|m/t|metric\s+ton(?:s)?|"
        r"metric\s+tonne(?:s)?|ton(?:s|nes|ne)?|t)\b",
        re.IGNORECASE,
    )

    def _bundle_id(self, filenames: list[str]) -> str:
        """Return stable short bundle id from source filenames."""

        seed = "|".join(sorted(name for name in filenames if name))
        digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]
        return f"docbundle-{digest}"

    def _select_primary_document(
        self,
        records: list[DocumentRecord],
        inputs: list[DocumentInput],
        child_bundles: Sequence[DocumentBundle] | None = None,
    ) -> DocumentRecord | None:
        """Select the best primary commercial goods document."""

        if child_bundles is None:
            return self._select_primary_document_legacy(records, inputs)

        inputs_by_filename = {document.filename: document for document in inputs}
        bundles_by_filename = {record.filename: bundle for bundle in child_bundles for record in bundle.documents[:1]}
        for record in records:
            self._set_primary_invoice_selection_trace(record, None, [], "")
        explicit_primary_names = {document.filename for document in inputs if document.is_primary}
        explicit_primary_records = [
            record
            for record in records
            if record.filename in explicit_primary_names
            and record.document_type == DocumentType.COMMERCIAL_INVOICE
            and record.role == DocumentRole.PRIMARY_GOODS_INVOICE
        ]
        if len(explicit_primary_records) == 1:
            score, reasons = self._primary_invoice_evidence_score(
                explicit_primary_records[0],
                inputs_by_filename.get(explicit_primary_records[0].filename),
                bundles_by_filename.get(explicit_primary_records[0].filename),
            )
            self._set_primary_invoice_selection_trace(
                explicit_primary_records[0],
                score,
                reasons,
                "selected_explicit_user_choice",
            )
            self._emit_primary_selection_event(
                "primary_selected_explicit_user_choice",
                commercial_invoice_count=sum(
                    1 for record in records if record.document_type == DocumentType.COMMERCIAL_INVOICE
                ),
                selected_document_type=explicit_primary_records[0].document_type.value,
                selected_role=explicit_primary_records[0].role.value,
            )
            return explicit_primary_records[0]
        if len(explicit_primary_records) > 1:
            for record in explicit_primary_records:
                score, reasons = self._primary_invoice_evidence_score(
                    record,
                    inputs_by_filename.get(record.filename),
                    bundles_by_filename.get(record.filename),
                )
                self._set_primary_invoice_selection_trace(
                    record,
                    score,
                    reasons,
                    "rejected_multiple_explicit_primary_candidates",
                )
            self._emit_primary_selection_event(
                "primary_not_found_multiple_explicit_ci_requires_review",
                commercial_invoice_count=len(explicit_primary_records),
            )
            return None
        if explicit_primary_names:
            explicit_record = next(
                (record for record in records if record.filename in explicit_primary_names),
                None,
            )
            self._emit_primary_selection_event(
                "primary_not_found_non_commercial_marked",
                commercial_invoice_count=0,
                selected_role=explicit_record.role.value if explicit_record else "",
                selected_document_type=explicit_record.document_type.value if explicit_record else "",
            )
            return None

        scored_candidates: list[tuple[float, DocumentRecord, list[str]]] = []
        for record in records:
            exclusion_reason = self._primary_invoice_candidate_exclusion_reason(
                record,
                inputs_by_filename.get(record.filename),
            )
            if exclusion_reason:
                if record.document_type == DocumentType.COMMERCIAL_INVOICE:
                    self._set_primary_invoice_selection_trace(
                        record,
                        None,
                        [exclusion_reason],
                        f"not_candidate_{exclusion_reason}",
                    )
                continue
            score, reasons = self._primary_invoice_evidence_score(
                record,
                inputs_by_filename.get(record.filename),
                bundles_by_filename.get(record.filename),
            )
            scored_candidates.append((score, record, reasons))

        if not scored_candidates:
            self._emit_primary_selection_event(
                "primary_not_found_missing_ci",
                commercial_invoice_count=0,
            )
            return None

        scored_candidates.sort(
            key=lambda item: (
                item[0],
                item[1].confidence,
                -self._primary_record_page_start(item[1]),
            ),
            reverse=True,
        )
        top_score, top_record, top_reasons = scored_candidates[0]
        if top_score < self._PRIMARY_INVOICE_STRONG_SCORE:
            for score, record, reasons in scored_candidates:
                self._set_primary_invoice_selection_trace(
                    record,
                    score,
                    reasons,
                    "rejected_weak_evidence",
                )
            self._emit_primary_selection_event(
                "primary_not_found_weak_ci_requires_review",
                commercial_invoice_count=len(scored_candidates),
                evidence_score=round(top_score, 2),
                selected_document_type=top_record.document_type.value,
                selected_role=top_record.role.value,
            )
            return None

        strong_candidates = [
            candidate for candidate in scored_candidates if candidate[0] >= self._PRIMARY_INVOICE_STRONG_SCORE
        ]
        if len(strong_candidates) > 1:
            for score, record, reasons in scored_candidates:
                decision = (
                    "rejected_competing_strong_candidate"
                    if score >= self._PRIMARY_INVOICE_STRONG_SCORE
                    else "rejected_weak_evidence"
                )
                self._set_primary_invoice_selection_trace(
                    record,
                    score,
                    reasons,
                    decision,
                )
            second_score, runner_up_record, runner_up_reasons = scored_candidates[1]
            self._emit_primary_selection_event(
                "primary_not_found_competing_ci_requires_review",
                commercial_invoice_count=len(scored_candidates),
                evidence_score=round(top_score, 2),
                runner_up_score=round(second_score, 2),
                evidence_reasons=",".join(top_reasons[:6]),
                runner_up_reasons=",".join(runner_up_reasons[:6]),
                selected_document_type=top_record.document_type.value,
                selected_role=top_record.role.value,
                runner_up_document_type=runner_up_record.document_type.value,
                runner_up_role=runner_up_record.role.value,
            )
            return None

        for score, record, reasons in scored_candidates:
            self._set_primary_invoice_selection_trace(
                record,
                score,
                reasons,
                "selected_strongest_evidence" if record.filename == top_record.filename else "rejected_weak_evidence",
            )
        self._emit_primary_selection_event(
            "primary_selected_evidence_score",
            commercial_invoice_count=len(scored_candidates),
            evidence_score=round(top_score, 2),
            evidence_reasons=",".join(top_reasons[:6]),
            selected_document_type=top_record.document_type.value,
            selected_role=top_record.role.value,
        )
        return top_record

    def _select_primary_document_legacy(
        self,
        records: list[DocumentRecord],
        inputs: list[DocumentInput],
    ) -> DocumentRecord | None:
        """Select a primary document for direct legacy helper calls."""

        commercial = [
            record
            for record in records
            if record.document_type == DocumentType.COMMERCIAL_INVOICE
            and record.role == DocumentRole.PRIMARY_GOODS_INVOICE
        ]
        if len(commercial) == 1:
            self._emit_primary_selection_event(
                "primary_selected_single_ci",
                commercial_invoice_count=len(commercial),
            )
            return commercial[0]
        if len(commercial) > 1:
            primary_names = {document.filename for document in inputs if document.is_primary}
            for record in commercial:
                if record.filename in primary_names:
                    self._emit_primary_selection_event(
                        "primary_selected_explicit_user_choice",
                        commercial_invoice_count=len(commercial),
                    )
                    return record
            self._emit_primary_selection_event(
                "primary_not_found_multiple_ci_requires_review",
                commercial_invoice_count=len(commercial),
            )
            return None
        primary_names = {document.filename for document in inputs if document.is_primary}
        for record in records:
            if record.filename not in primary_names:
                continue
            if (
                record.document_type == DocumentType.COMMERCIAL_INVOICE
                and record.role == DocumentRole.PRIMARY_GOODS_INVOICE
            ):
                self._emit_primary_selection_event(
                    "primary_selected_explicit_user_choice",
                    commercial_invoice_count=0,
                    selected_role=record.role.value,
                )
                return record
            self._emit_primary_selection_event(
                "primary_not_found_non_commercial_marked",
                commercial_invoice_count=0,
                selected_role=record.role.value,
                selected_document_type=record.document_type.value,
            )
            return None
        self._emit_primary_selection_event(
            "primary_not_found_missing_ci",
            commercial_invoice_count=0,
        )
        return None

    def _primary_invoice_candidate_exclusion_reason(
        self,
        record: DocumentRecord,
        document_input: DocumentInput | None,
    ) -> str:
        """Return why a record may not compete for primary invoice selection."""

        if record.document_type != DocumentType.COMMERCIAL_INVOICE:
            return "non_commercial_invoice_type"
        if record.role == DocumentRole.IGNORE:
            return "ignored"
        if self._document_input_is_image_only(document_input):
            return "image_only"
        if (
            document_input is not None
            and document_input.reviewer_confirmed
            and record.role != DocumentRole.PRIMARY_GOODS_INVOICE
        ):
            return "reviewer_selected_support_role"
        return ""

    def _document_input_is_image_only(self, document_input: DocumentInput | None) -> bool:
        """Return whether OCR text is only an image/empty-page placeholder."""

        if document_input is None:
            return False
        normalized = normalize_ocr_text(document_input.text).normalized_text.strip()
        if not normalized:
            return True
        if self._OCR_IMAGE_ONLY_RE.search(normalized):
            substantive_tokens = self._WORD_TOKEN_RE.findall(normalized)
            return len(substantive_tokens) <= 8
        return False

    @staticmethod
    def _set_primary_invoice_selection_trace(
        record: DocumentRecord,
        score: float | None,
        reasons: Sequence[str],
        decision: str,
    ) -> None:
        """Attach primary-invoice selection audit metadata to a document record."""

        record.primary_invoice_selection_score = round(score, 2) if score is not None else None
        record.primary_invoice_selection_reasons = [str(reason) for reason in reasons if str(reason).strip()]
        record.primary_invoice_selection_decision = decision

    def _primary_invoice_evidence_score(
        self,
        record: DocumentRecord,
        document_input: DocumentInput | None,
        bundle: DocumentBundle | None,
    ) -> tuple[float, list[str]]:
        """Return deterministic evidence score and short reason tags."""

        text = normalize_ocr_text(document_input.text if document_input else "").normalized_text
        title_text = f"{record.title}\n{text}".casefold()
        score = 0.0
        reasons: list[str] = []

        if self._has_primary_invoice_title_signal(record, title_text):
            score += 2.0
            reasons.append("title")
        if record.role == DocumentRole.PRIMARY_GOODS_INVOICE:
            score += 1.0
            reasons.append("primary_role")
        if document_input is not None and document_input.tentative_primary:
            score += 0.25
            reasons.append("tentative_primary")
        has_support_only_marker = self._has_non_primary_invoice_title_signal(title_text)
        if has_support_only_marker:
            score -= 5.0
            reasons.append("non_primary_title")
        else:
            score += 0.5
            reasons.append("no_support_only_markers")

        if bundle is None:
            return max(score, 0.0), reasons

        parties = bundle.declaration_facts.parties
        if parties.seller is not None and parties.buyer is not None:
            score += 3.0
            reasons.append("seller_buyer")
        elif parties.seller is not None or parties.buyer is not None:
            score += 1.0
            reasons.append("one_party")

        invoice = bundle.declaration_facts.invoice
        if invoice.invoice_number is not None:
            score += 1.0
            reasons.append("invoice_number")
        if invoice.invoice_date is not None:
            score += 1.0
            reasons.append("invoice_date")
        if bundle.declaration_facts.incoterms.incoterm is not None:
            score += 1.0
            reasons.append("incoterm")
        if invoice.goods_value is not None:
            score += 2.0
            reasons.append("goods_value")
        if invoice.total_amount is not None:
            score += 1.5
            reasons.append("total_amount")
        if bundle.goods_candidates or bundle.declaration_facts.goods.lines:
            score += 3.0
            reasons.append("goods_lines")
        elif self._has_goods_table_text_signal(title_text):
            score += 1.5
            reasons.append("goods_table_text")

        return max(score, 0.0), reasons

    @staticmethod
    def _has_primary_invoice_title_signal(
        record: DocumentRecord,
        text: str,
    ) -> bool:
        """Return whether title/text contains a commercial invoice heading."""

        return (
            "commercial invoice" in text
            or "invoice" in (record.title or "").casefold()
            or "faktura" in text
            or "facture commerciale" in text
        )

    @staticmethod
    def _has_non_primary_invoice_title_signal(text: str) -> bool:
        """Return whether title/text has a disqualifying support-doc heading."""

        return bool(
            re.search(
                r"\b("
                r"credit\s+note|certificate|certificate\s+of\s+analysis|certificate\s+of\s+quality|"
                r"certificate\s+of\s+origin|origin\s+certificate|notification|forwarding\s+letter|"
                r"freight\s+invoice|insurance\s+certificate|service\s+invoice|"
                r"packing\s+list|bill\s+of\s+lading|a\.?\s*t\.?\s*r\.?"
                r")\b",
                text,
                flags=re.IGNORECASE,
            )
        )

    @staticmethod
    def _has_goods_table_text_signal(text: str) -> bool:
        """Return whether text has a plausible goods/value table header."""

        has_goods_label = bool(re.search(r"\b(description|product|goods|commodity|item)\b", text, re.IGNORECASE))
        has_quantity = bool(re.search(r"\b(quantity|qty|net\s+weight|kg|pcs)\b", text, re.IGNORECASE))
        has_amount = bool(
            re.search(
                r"\b(unit\s+price|amount|total|goods\s+value|value|eur|usd|bgn)\b",
                text,
                re.IGNORECASE,
            )
        )
        return has_goods_label and has_quantity and has_amount

    @staticmethod
    def _primary_record_page_start(record: DocumentRecord) -> int:
        """Return page start for deterministic primary-candidate ordering."""

        return min(record.page_range) if record.page_range else 10_000

    def _build_primary_invoice_scope(
        self,
        records: list[DocumentRecord],
        primary_record: DocumentRecord | None,
    ) -> PrimaryInvoiceScope | None:
        """Return the selected primary invoice scope for same-parent segments."""

        if primary_record is None:
            return None
        parent_filename = primary_record.parent_filename or primary_record.filename
        source_file_id = primary_record.source_file_id
        included: list[PrimaryInvoiceScopeSegment] = []
        for record in records:
            if record.role == DocumentRole.IGNORE:
                continue
            if record.document_type not in {
                DocumentType.COMMERCIAL_INVOICE,
                DocumentType.CREDIT_NOTE,
            }:
                continue
            same_parent = (
                record.filename == primary_record.filename
                or (parent_filename and (record.parent_filename or record.filename) == parent_filename)
                or (source_file_id is not None and record.source_file_id == source_file_id)
            )
            if not same_parent:
                continue
            if record.filename == primary_record.filename:
                included_for = "primary_invoice"
            elif record.document_type == DocumentType.CREDIT_NOTE:
                included_for = "valuation_adjustment"
            else:
                included_for = "invoice_continuation"
            included.append(
                PrimaryInvoiceScopeSegment(
                    filename=record.filename,
                    parent_filename=record.parent_filename or parent_filename,
                    page_range=list(record.page_range),
                    document_type=record.document_type,
                    role=record.role,
                    included_for=included_for,
                )
            )
        included.sort(
            key=lambda segment: (
                min(segment.page_range) if segment.page_range else 10_000,
                segment.filename,
            )
        )
        return PrimaryInvoiceScope(
            parent_filename=parent_filename,
            selected_primary_document=primary_record.filename,
            included_segments=included,
        )

    def _emit_primary_selection_event(
        self,
        event_name: str,
        **fields: object,
    ) -> None:
        """Emit structured primary-selection telemetry.

        Args:
            event_name: Stable primary-selection branch name.
            **fields: Non-sensitive branch metadata.

        Returns:
            None.

        Raises:
            None.
        """

        logger.info(
            "document_reconciler.%s",
            event_name,
            extra={"event": event_name, **fields},
        )
        record_metric_tag("reconciler.primary_selection_branch", event_name)

    def _merge_goods_candidates(
        self,
        candidates: list[GoodsLineCandidate],
    ) -> list[GoodsLineCandidate]:
        """Deduplicate only exact representations of the same physical source row."""

        merged: dict[tuple[object, ...], GoodsLineCandidate] = {}
        for index, candidate in enumerate(candidates):
            key = self._goods_candidate_representation_key(candidate, fallback_index=index)
            existing = merged.get(key)
            if existing is None:
                merged[key] = candidate.model_copy(deep=True)
                continue
            if (
                existing.source_document_type != DocumentType.COMMERCIAL_INVOICE
                and candidate.source_document_type == DocumentType.COMMERCIAL_INVOICE
            ):
                merged[key] = candidate.model_copy(deep=True)
            else:
                merged[key].provenance.extend(candidate.provenance)
                missing_seen = set(merged[key].missing_information)
                for missing in candidate.missing_information:
                    if missing not in missing_seen:
                        merged[key].missing_information.append(missing)
                        missing_seen.add(missing)
        return list(merged.values())

    @staticmethod
    def _goods_candidate_representation_key(
        candidate: GoodsLineCandidate,
        *,
        fallback_index: int,
    ) -> tuple[object, ...]:
        """Return a lossless commercial-row and representation identity."""

        source_rows = tuple(
            sorted(
                (
                    provenance.source_document,
                    provenance.source_segment_id,
                    provenance.table_id or "",
                    provenance.row_number or 0,
                    provenance.line_number or 0,
                )
                for provenance in candidate.provenance
            )
        )
        representation_ids = tuple(
            sorted(
                {
                    *candidate.observation_ids,
                    *(
                        observation_id
                        for provenance in candidate.provenance
                        for observation_id in provenance.observation_ids
                    ),
                }
            )
        )
        # Without a physical row or immutable observation identity, preserving
        # both candidates is safer than silently merging two invoice rows.
        fallback_identity = (
            fallback_index
            if not source_rows and not representation_ids
            else None
        )
        return (
            " ".join(candidate.description.casefold().split()),
            ReconcilerMergingMixin._candidate_exact_number(
                candidate.exact_quantity,
                candidate.quantity,
            ),
            (candidate.unit or "").strip().upper(),
            ReconcilerMergingMixin._candidate_exact_number(
                candidate.exact_value,
                candidate.value,
            ),
            candidate.currency.strip().upper(),
            source_rows,
            representation_ids,
            fallback_identity,
        )

    @staticmethod
    def _candidate_exact_number(exact: object, legacy: object) -> Decimal | None:
        """Return the candidate number without binary-float comparison drift."""

        exact_value = getattr(exact, "value", None)
        if isinstance(exact_value, Decimal):
            return exact_value
        if legacy is None:
            return None
        return Decimal(str(legacy))

    @staticmethod
    def _goods_candidate_has_authoritative_source(
        candidate: GoodsLineCandidate,
        source_types_by_document: dict[str, DocumentType],
        source_roles_by_document: dict[str, DocumentRole],
    ) -> bool:
        """Return whether a candidate can contribute to declaration goods."""

        source_documents = [
            provenance.source_document for provenance in candidate.provenance if provenance.source_document
        ]
        if not source_documents:
            return source_authority_for_field(
                "goods.description",
                candidate.source_document_type,
                DocumentRole.UNKNOWN,
            ).selectable
        return any(
            source_authority_for_field(
                "goods.description",
                source_types_by_document.get(source_document, candidate.source_document_type),
                source_roles_by_document.get(source_document, DocumentRole.UNKNOWN),
                source_document=source_document,
            ).selectable
            for source_document in source_documents
        )

    def _merge_valuation_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> ValuationEvidence:
        """Merge valuation evidence from document-level bundles."""

        evidence = ValuationEvidence()
        missing_seen: set[str] = set()
        source_types_by_document = {
            record.filename: record.document_type for bundle in bundles for record in bundle.documents
        }
        source_roles_by_document = {record.filename: record.role for bundle in bundles for record in bundle.documents}
        for bundle in bundles:
            if (
                evidence.goods_value is None
                and bundle.valuation_evidence.goods_value
                and self._evidence_fact_is_authoritative(
                    "valuation.goods_value",
                    bundle.valuation_evidence.goods_value,
                    source_types_by_document,
                    source_roles_by_document,
                )
            ):
                evidence.goods_value = bundle.valuation_evidence.goods_value
            if (
                evidence.incoterm is None
                and bundle.valuation_evidence.incoterm
                and self._evidence_fact_is_authoritative(
                    "incoterm.incoterm",
                    bundle.valuation_evidence.incoterm,
                    source_types_by_document,
                    source_roles_by_document,
                )
            ):
                evidence.incoterm = bundle.valuation_evidence.incoterm
            if (
                evidence.named_place is None
                and bundle.valuation_evidence.named_place
                and self._evidence_fact_is_authoritative(
                    "incoterm.named_place",
                    bundle.valuation_evidence.named_place,
                    source_types_by_document,
                    source_roles_by_document,
                )
            ):
                evidence.named_place = bundle.valuation_evidence.named_place
            evidence.freight_amounts.extend(
                self._authoritative_evidence_facts(
                    "valuation.freight_amount",
                    bundle.valuation_evidence.freight_amounts,
                    source_types_by_document,
                    source_roles_by_document,
                )
            )
            evidence.insurance_amounts.extend(
                self._authoritative_evidence_facts(
                    "valuation.insurance_amount",
                    bundle.valuation_evidence.insurance_amounts,
                    source_types_by_document,
                    source_roles_by_document,
                )
            )
            for missing in bundle.valuation_evidence.missing_fields:
                if missing not in missing_seen:
                    evidence.missing_fields.append(missing)
                    missing_seen.add(missing)
        return evidence

    @staticmethod
    def _evidence_fact_is_authoritative(
        field_key: str,
        fact: EvidenceFact,
        source_types_by_document: dict[str, DocumentType],
        source_roles_by_document: dict[str, DocumentRole],
    ) -> bool:
        """Return whether an evidence fact can be consumed authoritatively."""

        source_document = fact.provenance[0].source_document if fact.provenance else ""
        authority = source_authority_for_field(
            field_key,
            source_types_by_document.get(source_document, DocumentType.UNKNOWN),
            source_roles_by_document.get(source_document, DocumentRole.UNKNOWN),
            source_document=source_document,
        )
        return authority.selectable

    @staticmethod
    def _authoritative_evidence_facts(
        field_key: str,
        facts: list[EvidenceFact],
        source_types_by_document: dict[str, DocumentType],
        source_roles_by_document: dict[str, DocumentRole],
    ) -> list[EvidenceFact]:
        """Return evidence facts supplied by authoritative document types."""

        authoritative: list[EvidenceFact] = []
        for fact in facts:
            source_document = fact.provenance[0].source_document if fact.provenance else ""
            authority = source_authority_for_field(
                field_key,
                source_types_by_document.get(source_document, DocumentType.UNKNOWN),
                source_roles_by_document.get(source_document, DocumentRole.UNKNOWN),
                source_document=source_document,
            )
            if not authority.selectable:
                continue
            authoritative.append(fact.model_copy(deep=True))
        return authoritative

    def _merge_origin_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> DocumentOriginEvidence:
        """Merge origin evidence from document-level bundles."""

        evidence = DocumentOriginEvidence()
        missing_seen: set[str] = set()
        source_types_by_document = {
            record.filename: record.document_type for bundle in bundles for record in bundle.documents
        }
        source_roles_by_document = {record.filename: record.role for bundle in bundles for record in bundle.documents}
        proof_keys: set[tuple[str, str, str]] = set()
        for bundle in bundles:
            origin = bundle.origin_evidence
            for proof in origin.proofs:
                source_document = self._origin_proof_source_document(proof.document_reference)
                source_document_type = source_types_by_document.get(
                    source_document,
                    DocumentType.UNKNOWN,
                )
                uses = document_field_evidence_uses(
                    source_document_type,
                    "origin.proof_type",
                    value=proof.value,
                    role=source_roles_by_document.get(source_document, DocumentRole.UNKNOWN),
                )
                if DocumentEvidenceUse.ORIGIN not in uses:
                    continue
                key = (
                    proof.evidence_type,
                    (proof.value or "").casefold(),
                    proof.document_reference or "",
                )
                if key in proof_keys:
                    continue
                evidence.proofs.append(proof.model_copy(deep=True))
                proof_keys.add(key)
            if (
                evidence.claimed_origin is None
                and origin.claimed_origin
                and self._evidence_fact_is_authoritative(
                    "country.origin_country",
                    origin.claimed_origin,
                    source_types_by_document,
                    source_roles_by_document,
                )
            ):
                evidence.claimed_origin = origin.claimed_origin
            if (
                evidence.dispatch_country is None
                and origin.dispatch_country
                and self._evidence_fact_is_authoritative(
                    "origin.dispatch_country",
                    origin.dispatch_country,
                    source_types_by_document,
                    source_roles_by_document,
                )
            ):
                evidence.dispatch_country = origin.dispatch_country
            if (
                evidence.proof_type is None
                and origin.proof_type
                and self._evidence_fact_is_authoritative(
                    "origin.proof_type",
                    origin.proof_type,
                    source_types_by_document,
                    source_roles_by_document,
                )
            ):
                evidence.proof_type = origin.proof_type
            if (
                evidence.supplier_declaration is None
                and origin.supplier_declaration
                and self._evidence_fact_is_authoritative(
                    "origin.supplier_declaration",
                    origin.supplier_declaration,
                    source_types_by_document,
                    source_roles_by_document,
                )
            ):
                evidence.supplier_declaration = origin.supplier_declaration
            evidence.origin_needs_review.extend(origin.origin_needs_review)
            evidence.invalid_country_codes.extend(origin.invalid_country_codes)
            evidence.bom_facts.extend(origin.bom_facts)
            for missing in origin.missing_fields:
                if missing not in missing_seen:
                    evidence.missing_fields.append(missing)
                    missing_seen.add(missing)
        return evidence

    @staticmethod
    def _origin_proof_source_document(document_reference: str | None) -> str:
        """Return the source filename from a compact origin proof reference."""

        if not document_reference:
            return ""
        return document_reference.split(" field=", 1)[0].split("#pages=", 1)[0].strip()

    def _merge_transport_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> TransportEvidence:
        """Merge transport evidence from document-level bundles."""

        evidence = TransportEvidence()
        source_types_by_document = {
            record.filename: record.document_type for bundle in bundles for record in bundle.documents
        }
        source_roles_by_document = {record.filename: record.role for bundle in bundles for record in bundle.documents}
        for bundle in bundles:
            transport = bundle.transport_evidence
            if evidence.route_from is None and transport.route_from:
                evidence.route_from = transport.route_from
            if evidence.route_to is None and transport.route_to:
                evidence.route_to = transport.route_to
            evidence.freight_amounts.extend(
                self._authoritative_evidence_facts(
                    "valuation.freight_amount",
                    transport.freight_amounts,
                    source_types_by_document,
                    source_roles_by_document,
                )
            )
            evidence.direct_transport_hints.extend(transport.direct_transport_hints)
        return evidence

    def _sync_evidence_from_declaration_facts(
        self,
        declaration_facts: DeclarationFactBundle,
        *,
        valuation_evidence: ValuationEvidence,
        origin_evidence: DocumentOriginEvidence,
        transport_evidence: TransportEvidence,
    ) -> None:
        """Align legacy evidence containers with merged declaration facts.

        Args:
            declaration_facts: Source-prioritized declaration facts.
            valuation_evidence: Valuation evidence to update in place.
            origin_evidence: Origin evidence to update in place.
            transport_evidence: Transport evidence to update in place.

        Returns:
            None.
        """

        if declaration_facts.invoice.goods_value is not None:
            valuation_evidence.goods_value = declaration_facts.invoice.goods_value.to_evidence_fact()
        if declaration_facts.incoterms.incoterm is not None:
            valuation_evidence.incoterm = declaration_facts.incoterms.incoterm.to_evidence_fact()
        if declaration_facts.incoterms.named_place is not None:
            valuation_evidence.named_place = declaration_facts.incoterms.named_place.to_evidence_fact()
        if declaration_facts.countries.origin_country is not None:
            origin_evidence.claimed_origin = declaration_facts.countries.origin_country.to_evidence_fact()
        if declaration_facts.countries.dispatch_country is not None:
            origin_evidence.dispatch_country = declaration_facts.countries.dispatch_country.to_evidence_fact()
        if declaration_facts.transport.route_from is not None:
            transport_evidence.route_from = declaration_facts.transport.route_from.to_evidence_fact()
        if declaration_facts.transport.route_to is not None:
            transport_evidence.route_to = declaration_facts.transport.route_to.to_evidence_fact()

    def _merge_declaration_facts(
        self,
        bundles: list[DocumentBundle],
        *,
        primary_invoice_scope: PrimaryInvoiceScope | None = None,
    ) -> DeclarationFactBundle:
        """Merge declaration facts from document-level bundles."""

        merged = DeclarationFactBundle()
        source_types_by_document = {
            record.filename: record.document_type for bundle in bundles for record in bundle.documents
        }
        source_roles_by_document = {record.filename: record.role for bundle in bundles for record in bundle.documents}
        primary_source_documents = self._primary_source_documents_from_scope(
            primary_invoice_scope,
        )
        declarations = [bundle.declaration_facts for bundle in bundles]
        for target_name in (
            "shipment",
            "parties",
            "packages",
            "transport",
            "invoice",
            "currencies",
            "incoterms",
            "countries",
            "reference_numbers",
        ):
            self._merge_fact_group_with_policy(
                merged,
                getattr(merged, target_name),
                [getattr(declaration, target_name) for declaration in declarations],
                source_types_by_document,
                source_roles_by_document,
                primary_source_documents,
            )

        for bundle in bundles:
            declaration = bundle.declaration_facts
            merged.goods.lines.extend(
                line.model_copy(deep=True)
                for line in declaration.goods.lines
                if self._declaration_goods_line_has_authoritative_source(
                    line,
                    source_types_by_document,
                    source_roles_by_document,
                )
            )
            existing_alternative_keys = {self._declaration_fact_dedup_key(fact) for fact in merged.alternatives}
            for fact in declaration.alternatives:
                key = self._declaration_fact_dedup_key(fact)
                if key in existing_alternative_keys:
                    continue
                merged.alternatives.append(fact.model_copy(deep=True))
                existing_alternative_keys.add(key)
            merged.conflicts.extend(conflict.model_copy(deep=True) for conflict in declaration.conflicts)

            for record in declaration.invoice.amount_records:
                source_document = (
                    record.amount.anchors[0].source_document
                    if record.amount.anchors
                    else ""
                )
                if (
                    primary_source_documents
                    and source_document not in primary_source_documents
                ):
                    continue
                if not any(
                    existing.record_id == record.record_id
                    for existing in merged.invoice.amount_records
                ):
                    merged.invoice.amount_records.append(record.model_copy(deep=True))

            for row in declaration.packages.rows:
                if not self._package_row_has_authoritative_source(
                    row,
                    source_types_by_document,
                    source_roles_by_document,
                ):
                    continue
                if not any(
                    existing.row_id == row.row_id
                    for existing in merged.packages.rows
                ):
                    merged.packages.rows.append(row.model_copy(deep=True))

            for route_leg in declaration.transport.route_legs:
                existing = next(
                    (
                        item
                        for item in merged.transport.route_legs
                        if item.leg_id == route_leg.leg_id
                    ),
                    None,
                )
                if existing is None:
                    merged.transport.route_legs.append(route_leg.model_copy(deep=True))
                elif existing.model_dump() != route_leg.model_dump():
                    merged.conflicts.append(
                        EvidenceConflict(
                            field_key="transport.route_legs",
                            values=[existing.leg_id, route_leg.leg_id],
                            explanation=(
                                "The same route-leg identifier has contradictory scope or location evidence."
                            ),
                        )
                    )

        merged.transport.route_legs.sort(key=lambda item: (item.sequence, item.leg_id))

        self._resolve_package_totals(merged)
        if len(
            {
                str(row.container_number.value).strip().upper()
                for row in merged.packages.rows
                if row.container_number is not None
                and row.semantic_level.value in {"line", "document_total"}
            }
        ) > 1:
            merged.conflicts = [
                conflict
                for conflict in merged.conflicts
                if conflict.field_key != "transport.container_number"
            ]

        self._attach_declaration_conflicts(merged, merged.conflicts)
        return merged

    @staticmethod
    def _package_row_has_authoritative_source(
        row: PackageContainerRow,
        source_types_by_document: dict[str, DocumentType],
        source_roles_by_document: dict[str, DocumentRole],
    ) -> bool:
        """Return whether a package row comes from an eligible packet document."""

        facts = row.facts()
        source_document = (
            facts[0].anchors[0].source_document
            if facts and facts[0].anchors
            else ""
        )
        if source_roles_by_document.get(source_document) == DocumentRole.IGNORE:
            return False
        return source_types_by_document.get(source_document) in {
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PACKING_LIST,
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.BILL_OF_LADING,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
        }

    @staticmethod
    def _declaration_goods_line_has_authoritative_source(
        line: DeclarationGoodsLine,
        source_types_by_document: dict[str, DocumentType],
        source_roles_by_document: dict[str, DocumentRole],
    ) -> bool:
        """Return whether at least one goods-line fact has selectable authority."""

        line_authority_facts = (
            line.description,
            line.quantity,
            line.unit,
            line.value,
            line.currency,
            line.origin_country,
            line.hs_code,
            line.package_count,
        )
        for fact in line_authority_facts:
            if fact is None:
                continue
            authority = source_authority_for_field(
                fact.key,
                source_types_by_document.get(
                    fact.anchors[0].source_document if fact.anchors else "",
                    DocumentType.UNKNOWN,
                ),
                source_roles_by_document.get(
                    fact.anchors[0].source_document if fact.anchors else "",
                    DocumentRole.UNKNOWN,
                ),
                source_document=fact.anchors[0].source_document if fact.anchors else "",
            )
            if authority.selectable:
                return True
        return False

    @staticmethod
    def _primary_source_documents_from_scope(
        primary_invoice_scope: PrimaryInvoiceScope | None,
    ) -> set[str]:
        """Return commercial-invoice source documents from selected primary scope."""

        if primary_invoice_scope is None:
            return set()
        return {
            segment.filename
            for segment in primary_invoice_scope.included_segments
            if segment.document_type == DocumentType.COMMERCIAL_INVOICE
        }

    @staticmethod
    def _declaration_fact_dedup_key(fact: DeclarationFact) -> tuple[str, str, str]:
        """Return a set-backed deduplication key for declaration alternatives."""

        normalized = normalize_conflict_value(fact.key, fact.value)
        source = fact.anchors[0].source_document if fact.anchors else ""
        return fact.key, f"{normalized.kind}:{normalized.key}", source

    def _merge_fact_group_with_policy(
        self,
        declaration_bundle: DeclarationFactBundle,
        target: object,
        sources: Sequence[object],
        source_types_by_document: dict[str, DocumentType],
        source_roles_by_document: dict[str, DocumentRole],
        primary_source_documents: set[str],
    ) -> None:
        """Merge one declaration fact group with source-priority policy."""

        for field_name in type(target).model_fields:
            candidates = [incoming for source in sources if (incoming := getattr(source, field_name)) is not None]
            if not candidates:
                continue
            if isinstance(candidates[0], list):
                continue
            field_key = candidates[0].key
            result = merge_declaration_fact_candidates(
                field_key,
                candidates,
                source_types_by_document,
                source_roles_by_document,
                primary_source_documents=primary_source_documents,
            )
            if result.selected_fact is not None:
                setattr(target, field_name, result.selected_fact)
            declaration_bundle.alternatives.extend(fact.model_copy(deep=True) for fact in result.rejected_alternatives)
            if result.conflict is not None:
                declaration_bundle.conflicts.append(result.conflict)

    def _merge_fact_group(self, target: object, source: object) -> None:
        """Copy first available facts from source group into target group."""

        for field_name in type(target).model_fields:
            current = getattr(target, field_name)
            incoming = getattr(source, field_name)
            if current is None and incoming is not None:
                setattr(target, field_name, incoming.model_copy(deep=True))

    def _post_merge_missing_information(
        self,
        bundle: DeclarationFactBundle,
        *,
        merged_goods: list[GoodsLineCandidate],
        primary_record: DocumentRecord | None,
    ) -> list[str]:
        """Evaluate bundle-level missing information after source merging.

        Args:
            bundle: Merged declaration facts.
            merged_goods: Merged goods candidates.
            primary_record: Selected primary commercial invoice, if any.

        Returns:
            Missing-information keys for the whole document bundle.
        """

        missing: list[str] = []
        has_goods_value = bundle.invoice.goods_value is not None or any(
            line.value is not None for line in bundle.goods.lines
        )
        if merged_goods and (primary_record is None or not has_goods_value):
            missing.append("commercial_invoice_value")
        return missing

    def _merge_missing_information(
        self,
        bundles: list[DocumentBundle],
    ) -> list[str]:
        """Merge missing-information keys preserving first-seen order."""

        missing: list[str] = []
        seen: set[str] = set()
        for bundle in bundles:
            for item in bundle.missing_information:
                if item not in seen:
                    missing.append(item)
                    seen.add(item)
        return missing

    def _build_supporting_evidence_store(
        self,
        child_bundles: Sequence[DocumentBundle],
        records: Sequence[DocumentRecord],
        primary_record: DocumentRecord | None,
        entity_links: Sequence[EntityGraphLink],
    ) -> SupportingDocumentEvidenceStore:
        """Build a typed store for supporting facts and candidates."""

        store = SupportingDocumentEvidenceStore()
        records_by_document = {record.filename: record for record in records if record.filename}
        links_by_source_id = {link.source_entity_id: link for link in entity_links}

        def link_for(record: DocumentRecord) -> EntityGraphLink | None:
            return links_by_source_id.get(record.document_id or record.segment_id)

        seen: set[tuple[str, str, str, str, str]] = set()

        def add_item(item: SupportingDocumentEvidenceItem) -> None:
            key = (
                item.kind,
                item.field_key,
                item.source_document,
                repr(item.value),
                item.excerpt,
            )
            if key in seen:
                return
            store.add_item(item)
            seen.add(key)

        for record in records:
            if not self._is_supporting_evidence_record(record, primary_record):
                continue
            add_item(
                self._supporting_record_evidence_item(
                    record,
                    link_for(record),
                )
            )

        for bundle in child_bundles:
            for candidate in bundle.goods_candidates:
                for source_document in self._candidate_source_documents(candidate):
                    record = records_by_document.get(source_document)
                    if record is None or not self._is_supporting_evidence_record(record, primary_record):
                        continue
                    add_item(
                        self._supporting_candidate_evidence_item(
                            candidate,
                            record,
                            link_for(record),
                        )
                    )

            for fact in (*bundle.declaration_facts.all_facts(), *bundle.declaration_facts.alternatives):
                for source_document in self._fact_source_documents(fact):
                    record = records_by_document.get(source_document)
                    if record is None or not self._is_supporting_evidence_record(record, primary_record):
                        continue
                    add_item(
                        self._supporting_fact_evidence_item(
                            fact,
                            record,
                            link_for(record),
                        )
                    )

            for item in bundle.supporting_evidence_store.all_items():
                record = records_by_document.get(item.source_document)
                if record is None or not self._is_supporting_evidence_record(record, primary_record):
                    continue
                add_item(
                    self._supporting_existing_evidence_item(
                        item,
                        record,
                        link_for(record),
                    )
                )

        return store

    @staticmethod
    def _is_supporting_evidence_record(
        record: DocumentRecord,
        primary_record: DocumentRecord | None,
    ) -> bool:
        """Return whether a record belongs in the supporting evidence store."""

        if primary_record is not None and record.filename == primary_record.filename:
            return False
        return record.role != DocumentRole.PRIMARY_GOODS_INVOICE

    def _supporting_record_evidence_item(
        self,
        record: DocumentRecord,
        link: EntityGraphLink | None,
    ) -> SupportingDocumentEvidenceItem:
        """Return a store item that preserves document-level evidence."""

        legal_function = record.legal_function or document_legal_function(record.document_type)
        field_key = "document.legal_function"
        uses = self._effective_supporting_evidence_uses(
            record.usable_for or document_evidence_uses(record.document_type, record.role),
            link,
            document_type=record.document_type,
            field_key=field_key,
        )
        reliability = (
            "review_only"
            if uses == [DocumentEvidenceUse.REVIEW_ONLY]
            else document_source_reliability_for_field(
                record.document_type,
                field_key,
                role=record.role,
            )
        )
        strength = "audit_only" if reliability == "review_only" else "corroborating"
        fact_reliability = document_fact_reliability(
            record.document_type,
            field_key,
            role=record.role,
            allowed_uses=list(uses),
        )
        excerpt = self._record_evidence_excerpt(record, legal_function)
        return SupportingDocumentEvidenceItem(
            bucket=supporting_evidence_bucket_for_field(
                record.document_type,
                field_key,
                legal_function=legal_function,
            ),
            kind="document_record",
            field_key=field_key,
            source_document=record.filename,
            source_document_type=record.document_type,
            source_role=record.role,
            legal_function=legal_function,
            value={
                "document_type": record.document_type.value,
                "role": record.role.value,
                "legal_function": legal_function,
            },
            excerpt=excerpt,
            provenance=self._record_evidence_provenance(record, field_key, excerpt),
            usable_for=list(uses),
            source_reliability_for_field=reliability,
            evidence_strength=strength,
            reliability=fact_reliability,
            requires_review=True,
            can_create_goods_line=False,
            link_applicability=self._link_applicability(link),
            shipment_linkage=self._link_shipment_linkage(link),
            notes="Supporting document retained as reviewable evidence.",
            use_explanation=self._supporting_fact_use_explanation(
                fact_reliability,
                uses,
                link,
            ),
        )

    def _supporting_fact_evidence_item(
        self,
        fact: DeclarationFact,
        record: DocumentRecord,
        link: EntityGraphLink | None,
    ) -> SupportingDocumentEvidenceItem:
        """Return a store item for one supporting declaration fact."""

        legal_function = record.legal_function or document_legal_function(record.document_type)
        uses = self._effective_supporting_evidence_uses(
            document_field_evidence_uses(
                record.document_type,
                fact.key,
                value=fact.value,
                role=record.role,
            ),
            link,
            document_type=record.document_type,
            field_key=fact.key,
        )
        reliability = (
            "review_only"
            if uses == [DocumentEvidenceUse.REVIEW_ONLY]
            else document_source_reliability_for_field(
                record.document_type,
                fact.key,
                value=fact.value,
                role=record.role,
            )
        )
        strength = (
            "audit_only"
            if uses == [DocumentEvidenceUse.REVIEW_ONLY]
            else document_evidence_strength_for_field(
                record.document_type,
                fact.key,
                value=fact.value,
                role=record.role,
            )
        )
        fact_reliability = document_fact_reliability(
            record.document_type,
            fact.key,
            value=fact.value,
            role=record.role,
            allowed_uses=list(uses),
        )
        provenance = [
            anchor.to_provenance() for anchor in fact.anchors if anchor.source_document == record.filename
        ] or [anchor.to_provenance() for anchor in fact.anchors]
        excerpt = self._fact_evidence_excerpt(fact, record.filename)
        return SupportingDocumentEvidenceItem(
            bucket=supporting_evidence_bucket_for_field(
                record.document_type,
                fact.key,
                value=fact.value,
                legal_function=legal_function,
            ),
            kind="declaration_fact",
            field_key=fact.key,
            source_document=record.filename,
            source_document_type=record.document_type,
            source_role=record.role,
            legal_function=legal_function,
            value=fact.value,
            excerpt=excerpt,
            provenance=provenance,
            usable_for=uses,
            source_reliability_for_field=reliability,
            evidence_strength=strength,
            reliability=fact_reliability,
            requires_review=True,
            can_create_goods_line=False,
            link_applicability=self._link_applicability(link),
            shipment_linkage=self._link_shipment_linkage(link),
            notes=fact.notes or "Supporting fact retained without auto-promotion.",
            use_explanation=self._supporting_fact_use_explanation(
                fact_reliability,
                uses,
                link,
            ),
        )

    def _supporting_candidate_evidence_item(
        self,
        candidate: GoodsLineCandidate,
        record: DocumentRecord,
        link: EntityGraphLink | None,
    ) -> SupportingDocumentEvidenceItem:
        """Return a store item for a supporting goods candidate."""

        legal_function = record.legal_function or document_legal_function(record.document_type)
        field_key = "goods.candidate"
        uses = self._effective_supporting_evidence_uses(
            document_field_evidence_uses(
                record.document_type,
                "goods.description",
                value=candidate.description,
                role=record.role,
            ),
            link,
            document_type=record.document_type,
            field_key="goods.description",
        )
        reliability = (
            "review_only"
            if uses == [DocumentEvidenceUse.REVIEW_ONLY]
            else document_source_reliability_for_field(
                record.document_type,
                "goods.description",
                value=candidate.description,
                role=record.role,
            )
        )
        strength = (
            "audit_only"
            if uses == [DocumentEvidenceUse.REVIEW_ONLY]
            else document_evidence_strength_for_field(
                record.document_type,
                "goods.description",
                value=candidate.description,
                role=record.role,
            )
        )
        fact_reliability = document_fact_reliability(
            record.document_type,
            "goods.description",
            value=candidate.description,
            role=record.role,
            allowed_uses=list(uses),
        )
        candidate_provenance = [
            provenance for provenance in candidate.provenance if provenance.source_document == record.filename
        ] or list(candidate.provenance)
        excerpt = next((provenance.excerpt for provenance in candidate_provenance if provenance.excerpt), "")
        return SupportingDocumentEvidenceItem(
            bucket=supporting_evidence_bucket_for_field(
                record.document_type,
                field_key,
                value=candidate.description,
                legal_function=legal_function,
            ),
            kind="goods_candidate",
            field_key=field_key,
            source_document=record.filename,
            source_document_type=record.document_type,
            source_role=record.role,
            legal_function=legal_function,
            value={
                "description": candidate.description,
                "value": candidate.value,
                "currency": candidate.currency,
                "quantity": candidate.quantity,
                "unit": candidate.unit,
            },
            excerpt=excerpt or candidate.description,
            provenance=candidate_provenance,
            usable_for=uses,
            source_reliability_for_field=reliability,
            evidence_strength=strength,
            reliability=fact_reliability,
            requires_review=True,
            can_create_goods_line=False,
            link_applicability=self._link_applicability(link),
            shipment_linkage=self._link_shipment_linkage(link),
            notes="Supporting goods candidate retained for review and not auto-promoted.",
            use_explanation=self._supporting_fact_use_explanation(
                fact_reliability,
                uses,
                link,
            ),
        )

    def _supporting_existing_evidence_item(
        self,
        item: SupportingDocumentEvidenceItem,
        record: DocumentRecord,
        link: EntityGraphLink | None,
    ) -> SupportingDocumentEvidenceItem:
        """Return a carried-forward child-store item gated by packet metadata."""

        legal_function = record.legal_function or document_legal_function(record.document_type)
        policy_uses = list(item.usable_for) or [DocumentEvidenceUse.REVIEW_ONLY]
        field_policy_uses = document_field_evidence_uses(
            record.document_type,
            item.field_key,
            value=item.value,
            role=record.role,
        )
        use_field_policy = self._is_linked_service_charge_field(
            record.document_type,
            item.field_key,
            field_policy_uses,
        )
        if use_field_policy:
            policy_uses = field_policy_uses
        elif record.usable_for == [DocumentEvidenceUse.REVIEW_ONLY]:
            policy_uses = [DocumentEvidenceUse.REVIEW_ONLY]
        uses = self._effective_supporting_evidence_uses(
            policy_uses,
            link,
            document_type=record.document_type,
            field_key=item.field_key,
        )
        if uses == [DocumentEvidenceUse.REVIEW_ONLY]:
            reliability = "review_only"
            strength = "audit_only"
        elif use_field_policy:
            reliability = document_source_reliability_for_field(
                record.document_type,
                item.field_key,
                value=item.value,
                role=record.role,
            )
            strength = document_evidence_strength_for_field(
                record.document_type,
                item.field_key,
                value=item.value,
                role=record.role,
            )
        else:
            reliability = item.source_reliability_for_field
            strength = item.evidence_strength
        fact_reliability = document_fact_reliability(
            record.document_type,
            item.field_key,
            value=item.value,
            role=record.role,
            allowed_uses=list(uses),
        )
        value = item.value
        if item.kind == "document_record":
            value = {
                "document_type": record.document_type.value,
                "role": record.role.value,
                "legal_function": legal_function,
            }
        return item.model_copy(
            update={
                "bucket": supporting_evidence_bucket_for_field(
                    record.document_type,
                    item.field_key,
                    value=item.value,
                    legal_function=legal_function,
                ),
                "source_document_type": record.document_type,
                "source_role": record.role,
                "legal_function": legal_function,
                "value": value,
                "usable_for": uses,
                "source_reliability_for_field": reliability,
                "evidence_strength": strength,
                "reliability": fact_reliability,
                "requires_review": True,
                "can_create_goods_line": False,
                "link_applicability": self._link_applicability(link),
                "shipment_linkage": self._link_shipment_linkage(link),
                "use_explanation": self._supporting_fact_use_explanation(
                    fact_reliability,
                    uses,
                    link,
                ),
            }
        )

    @staticmethod
    def _effective_supporting_evidence_uses(
        policy_uses: list[DocumentEvidenceUse],
        link: EntityGraphLink | None,
        *,
        document_type: DocumentType = DocumentType.UNKNOWN,
        field_key: str = "",
    ) -> list[DocumentEvidenceUse]:
        """Return evidence uses allowed by the primary-document link."""

        if link is None or link.decision is not LinkDecision.APPROVED:
            return [DocumentEvidenceUse.REVIEW_ONLY]
        if ReconcilerMergingMixin._is_linked_service_charge_field(
            document_type,
            field_key,
            policy_uses,
        ):
            return list(policy_uses)
        if not link.usable_for:
            return list(policy_uses) or [DocumentEvidenceUse.REVIEW_ONLY]
        allowed = [use for use in policy_uses if use.value in link.usable_for]
        return allowed or [DocumentEvidenceUse.REVIEW_ONLY]

    @staticmethod
    def _is_linked_service_charge_field(
        document_type: DocumentType,
        field_key: str,
        policy_uses: list[DocumentEvidenceUse],
    ) -> bool:
        """Return whether a linked service-invoice charge may support valuation."""

        if document_type != DocumentType.SERVICE_INVOICE:
            return False
        if DocumentEvidenceUse.VALUATION not in policy_uses:
            return False
        return field_key.casefold() in {
            "valuation.service_charge",
            "valuation.service_amount",
            "valuation.service_net_amount",
            "valuation.service_tax_amount",
            "valuation.service_gross_amount",
            "valuation.service_scope",
            "valuation.route_leg",
            "currency.service_currency",
        }

    @staticmethod
    def _supporting_fact_use_explanation(
        reliability: SupportingFactReliability,
        allowed_uses: list[DocumentEvidenceUse],
        link: EntityGraphLink | None,
    ) -> str:
        """Return a deterministic reviewer explanation for fact disposition."""

        if reliability is SupportingFactReliability.IGNORE:
            return "Ignored by document policy; no downstream use is allowed."
        if reliability is SupportingFactReliability.AUDIT_ONLY:
            return "Retained for audit context only; it cannot support declaration facts or final decisions."
        exclusion_reasons = list(link.exclusion_reasons) if link is not None else []
        if reliability is SupportingFactReliability.REVIEW_ONLY:
            reason = "; ".join(exclusion_reasons) or (
                "document or field policy requires explicit reviewer confirmation"
            )
            return f"Visible for reviewer rescue only; not auto-used because {reason}."
        domain_uses = [use.value for use in allowed_uses if use is not DocumentEvidenceUse.REVIEW_ONLY]
        uses_text = ", ".join(domain_uses) or "no automated workflow"
        if reliability is SupportingFactReliability.AUTHORITATIVE_FOR_FIELD:
            return (
                f"Authoritative only for this field and allowed for {uses_text}; "
                "it cannot create a declaration goods line."
            )
        return f"May corroborate {uses_text}; it cannot silently create or replace a declaration goods line."

    @staticmethod
    def _candidate_source_documents(candidate: GoodsLineCandidate) -> list[str]:
        """Return source documents referenced by a goods candidate."""

        sources: list[str] = []
        for provenance in candidate.provenance:
            if provenance.source_document and provenance.source_document not in sources:
                sources.append(provenance.source_document)
        return sources

    @staticmethod
    def _fact_source_documents(fact: DeclarationFact) -> list[str]:
        """Return source documents referenced by a declaration fact."""

        sources: list[str] = []
        for anchor in fact.anchors:
            if anchor.source_document and anchor.source_document not in sources:
                sources.append(anchor.source_document)
        return sources

    @staticmethod
    def _record_evidence_excerpt(
        record: DocumentRecord,
        legal_function: str,
    ) -> str:
        """Return a compact source excerpt for a document-level item."""

        for provenance in record.provenance:
            if provenance.excerpt:
                return provenance.excerpt
        for fact in record.facts:
            for provenance in fact.provenance:
                if provenance.excerpt:
                    return provenance.excerpt
        return record.title or legal_function or record.document_type.value

    @staticmethod
    def _record_evidence_provenance(
        record: DocumentRecord,
        field_key: str,
        excerpt: str,
    ) -> list[EvidenceProvenance]:
        """Return provenance for a document-level item."""

        if record.provenance:
            return [provenance.model_copy(update={"field_path": field_key}) for provenance in record.provenance[:3]]
        return [
            EvidenceProvenance(
                source_document=record.filename,
                source_type="document_reconciliation",
                field_path=field_key,
                excerpt=excerpt,
                page_number=record.page_range[0] if record.page_range else None,
                confidence=record.confidence,
            )
        ]

    @staticmethod
    def _fact_evidence_excerpt(
        fact: DeclarationFact,
        source_document: str,
    ) -> str:
        """Return the best excerpt for a fact/source pair."""

        for anchor in fact.anchors:
            if anchor.source_document == source_document and anchor.excerpt:
                return anchor.excerpt
        for anchor in fact.anchors:
            if anchor.excerpt:
                return anchor.excerpt
        return str(fact.value or "")[:240]

    @staticmethod
    def _link_applicability(
        link: EntityGraphLink | None,
    ) -> DocumentLinkApplicability:
        """Return link applicability for a store item."""

        if link is None:
            return DocumentLinkApplicability.NEEDS_REVIEW
        return {
            LinkDecision.APPROVED: DocumentLinkApplicability.LINKED,
            LinkDecision.REJECTED: DocumentLinkApplicability.UNLINKED,
        }.get(link.decision, DocumentLinkApplicability.NEEDS_REVIEW)

    @staticmethod
    def _link_shipment_linkage(
        link: EntityGraphLink | None,
    ) -> DocumentShipmentLinkage:
        """Return shipment linkage for a store item."""

        if link is None:
            return DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
        return DocumentShipmentLinkage(link.shipment_linkage)

    def _build_document_links(
        self,
        records: list[DocumentRecord],
        primary_record: DocumentRecord | None,
        child_bundles: list[DocumentBundle] | None = None,
    ) -> list[EntityGraphLink]:
        """Build evidence-scored links to the primary commercial invoice."""

        if primary_record is None:
            return []
        bundles_by_id: dict[str, DocumentBundle] = {}
        for bundle in child_bundles or []:
            for record in bundle.documents:
                stable_id = record.document_id or record.segment_id
                if stable_id:
                    bundles_by_id[stable_id] = bundle
        primary_bundle = bundles_by_id.get(primary_record.document_id or primary_record.segment_id)
        links: list[EntityGraphLink] = []
        for record in records:
            if not (record.document_id or record.segment_id):
                continue
            if (record.document_id or record.segment_id) == (primary_record.document_id or primary_record.segment_id):
                continue
            support_bundle = bundles_by_id.get(record.document_id or record.segment_id)
            links.append(
                self._assess_document_link(
                    primary_record,
                    record,
                    primary_bundle=primary_bundle,
                    support_bundle=support_bundle,
                )
            )
        return links

    def _assess_document_link(
        self,
        primary_record: DocumentRecord,
        support_record: DocumentRecord,
        *,
        primary_bundle: DocumentBundle | None,
        support_bundle: DocumentBundle | None,
    ) -> EntityGraphLink:
        """Score whether one support document applies to the primary invoice."""

        primary_refs = self._bundle_reference_tokens(primary_bundle)
        support_refs = self._bundle_reference_tokens(support_bundle)
        shared_refs = sorted(primary_refs & support_refs)

        primary_ids = self._bundle_item_identifiers(primary_bundle)
        support_ids = self._bundle_item_identifiers(support_bundle)
        shared_ids = sorted(primary_ids & support_ids)

        primary_goods = self._bundle_goods_tokens(primary_bundle)
        support_goods = self._bundle_goods_tokens(support_bundle)
        shared_goods = sorted(primary_goods & support_goods)
        product_mismatch = bool(primary_goods and support_goods and not shared_goods)
        primary_quantities = self._bundle_quantity_tokens(primary_bundle)
        support_quantities = self._bundle_quantity_tokens(support_bundle)
        shared_quantities = sorted(primary_quantities & support_quantities)
        same_parent_bundle = (
            primary_record.source_file_id is not None and primary_record.source_file_id == support_record.source_file_id
        )

        party_overlap = self._bundle_party_tokens(primary_bundle) & self._bundle_party_tokens(support_bundle)
        date_overlap = self._bundle_date_tokens(primary_bundle) & self._bundle_date_tokens(support_bundle)
        primary_invoice_identity = self._invoice_identity(primary_bundle)
        support_invoice_identity = self._invoice_identity(support_bundle)
        matching_invoice_fields = tuple(
            field
            for field in (
                "invoice_number",
                "seller",
                "buyer",
                "currency",
                "amount",
                "date",
                "line_fingerprint",
            )
            if primary_invoice_identity.get(field)
            and primary_invoice_identity.get(field) == support_invoice_identity.get(field)
        )
        conflicting_invoice_fields = tuple(
            field
            for field in (
                "invoice_number",
                "seller",
                "buyer",
                "currency",
                "amount",
                "date",
                "line_fingerprint",
            )
            if primary_invoice_identity.get(field)
            and support_invoice_identity.get(field)
            and primary_invoice_identity.get(field) != support_invoice_identity.get(field)
        )
        medium_score = (
            int(bool(party_overlap)) + int(bool(date_overlap)) + int(bool(shared_goods)) + int(bool(shared_quantities))
        )
        same_invoice_representation = (
            primary_record.document_type == DocumentType.COMMERCIAL_INVOICE
            and support_record.document_type == DocumentType.COMMERCIAL_INVOICE
            and "invoice_number" in matching_invoice_fields
            and len(matching_invoice_fields) >= 5
            and not conflicting_invoice_fields
        )
        credit_debit_relation = (
            support_record.document_type == DocumentType.CREDIT_NOTE
            and bool(shared_refs)
            and bool(party_overlap or date_overlap or shared_goods)
        )

        reasons: list[str] = []
        evidence: list[EvidenceProvenance] = []
        if shared_refs:
            reasons.append(f"shared shipment reference: {', '.join(shared_refs[:3])}")
            evidence.extend(self._link_evidence(support_record, "document_link.shared_reference"))
        if shared_ids:
            reasons.append(f"shared item identifier: {', '.join(shared_ids[:3])}")
            evidence.extend(self._link_evidence(support_record, "document_link.shared_item_identifier"))
        if shared_goods:
            reasons.append(f"matching goods terms: {', '.join(shared_goods[:3])}")
        if shared_quantities:
            reasons.append(f"matching quantity/weight: {', '.join(shared_quantities[:3])}")
        if party_overlap:
            reasons.append("shared party details")
        if date_overlap:
            reasons.append("matching document date")
        if same_parent_bundle:
            reasons.append("same bundled upload")
        if same_invoice_representation:
            reasons.append("matching commercial invoice representation")
            reasons.extend(f"matching invoice {field}" for field in matching_invoice_fields)
        if credit_debit_relation:
            reasons.append("credit/debit document references the primary invoice")

        has_strong_link = bool(shared_refs or shared_ids or same_parent_bundle)
        has_medium_link = medium_score >= 2 and not product_mismatch
        has_current_origin_proof = self._has_current_origin_proof(
            support_record,
            support_bundle,
        )
        if (has_strong_link or has_medium_link or has_current_origin_proof) and not product_mismatch:
            applicability = DocumentLinkApplicability.LINKED
            if same_invoice_representation:
                relation = "represents_same_invoice_transaction"
            elif credit_debit_relation:
                relation = "adjusts_invoice_value"
            elif has_current_origin_proof and not (has_strong_link or has_medium_link):
                relation = "supports_primary_origin_document"
            else:
                relation = "supports_primary_goods_document"
            confidence = min(
                0.95,
                max(
                    0.75 if has_strong_link or has_current_origin_proof else 0.7,
                    min(primary_record.confidence, support_record.confidence) + (0.1 if has_strong_link else 0.0),
                ),
            )
            scope = DocumentLinkScope.ITEM if shared_ids else DocumentLinkScope.SHIPMENT
            usable_for = self._evidence_uses_for_document(support_record)
            exclusion_reasons: list[str] = []
        elif has_strong_link or medium_score >= 1:
            applicability = DocumentLinkApplicability.NEEDS_REVIEW
            relation = "possible_supporting_document"
            confidence = 0.55 if has_strong_link else 0.45
            scope = DocumentLinkScope.ITEM if shared_ids else DocumentLinkScope.UNKNOWN
            usable_for = [DocumentEvidenceUse.REVIEW_ONLY]
            exclusion_reasons = [
                "supporting document requires reviewer confirmation before it can affect customs decisions"
            ]
            if product_mismatch:
                exclusion_reasons.append("goods description differs from the primary commercial invoice")
        else:
            applicability = DocumentLinkApplicability.UNLINKED
            relation = "uploaded_with_unrelated_primary"
            confidence = 0.2
            scope = DocumentLinkScope.UNKNOWN
            usable_for = [DocumentEvidenceUse.REVIEW_ONLY]
            exclusion_reasons = ["no shared shipment reference with the primary commercial invoice"]
            if product_mismatch:
                exclusion_reasons.append("goods description differs from the primary commercial invoice")

        shipment_linkage = self._shipment_linkage_for_document(
            support_record,
            applicability=applicability,
            has_strong_link=has_strong_link,
            shared_goods=bool(shared_goods),
            shared_quantities=bool(shared_quantities),
        )
        source_id = support_record.document_id or support_record.segment_id
        target_id = primary_record.document_id or primary_record.segment_id
        evidence_items = evidence or support_record.provenance
        evidence_payload_json = json.dumps(
            {
                "source_entity_id": source_id,
                "target_entity_id": target_id,
                "relation": relation,
                "scope": scope.value,
                "reasons": sorted(reasons),
                "provenance": sorted(
                    (
                        {
                            "field_path": item.field_path,
                            "observation_ids": sorted(item.observation_ids),
                            "page_number": item.page_number,
                        }
                        for item in evidence_items
                    ),
                    key=lambda item: json.dumps(item, sort_keys=True),
                ),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        evidence_sha256 = hashlib.sha256(evidence_payload_json.encode()).hexdigest()
        extracted_observation_ids = tuple(
            sorted({observation_id for item in evidence_items for observation_id in item.observation_ids})
        )
        if extracted_observation_ids:
            observations = tuple(
                EntityLinkObservation(
                    observation_id=observation_id,
                    source_entity_id=source_id,
                    target_entity_id=target_id,
                    rule_id="source_observation_link.v1",
                    evidence_payload_json=evidence_payload_json,
                    evidence_sha256=evidence_sha256,
                )
                for observation_id in extracted_observation_ids
            )
        elif evidence_items or reasons:
            observations = (
                EntityLinkObservation(
                    observation_id=f"link-observation:{evidence_sha256[:24]}",
                    source_entity_id=source_id,
                    target_entity_id=target_id,
                    rule_id="deterministic_document_link.v1",
                    evidence_payload_json=evidence_payload_json,
                    evidence_sha256=evidence_sha256,
                ),
            )
        else:
            observations = ()
        observation_ids = tuple(item.observation_id for item in observations)
        decision = {
            DocumentLinkApplicability.LINKED: LinkDecision.APPROVED,
            DocumentLinkApplicability.UNLINKED: LinkDecision.REJECTED,
        }.get(applicability, LinkDecision.CANDIDATE)
        if decision is LinkDecision.APPROVED and not observation_ids:
            decision = LinkDecision.CANDIDATE
        link_id = (
            "entity-link:"
            + hashlib.sha256(f"{source_id}|{target_id}|{relation}|{scope.value}".encode()).hexdigest()[:24]
        )
        return EntityGraphLink(
            link_id=link_id,
            source_entity_id=source_id,
            target_entity_id=target_id,
            link_type=relation,
            confidence=Decimal(str(confidence)),
            observation_ids=observation_ids,
            observations=observations,
            decision=decision,
            scope=scope.value,
            usable_for=tuple(item.value for item in usable_for),
            shipment_linkage=shipment_linkage.value,
            exclusion_reasons=tuple(exclusion_reasons),
        )

    def _has_current_origin_proof(
        self,
        record: DocumentRecord,
        bundle: DocumentBundle | None,
    ) -> bool:
        """Return whether a support document has usable origin-country proof."""

        if record.document_type not in {
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
        }:
            return False
        if record.role != DocumentRole.SUPPORTING_ORIGIN and DocumentEvidenceUse.ORIGIN not in record.usable_for:
            return False
        if bundle is None or bundle.origin_evidence.claimed_origin is None:
            return False
        return any(
            provenance.source_document == record.filename
            for provenance in bundle.origin_evidence.claimed_origin.provenance
        )

    def _shipment_linkage_for_document(
        self,
        record: DocumentRecord,
        *,
        applicability: DocumentLinkApplicability,
        has_strong_link: bool,
        shared_goods: bool,
        shared_quantities: bool,
    ) -> DocumentShipmentLinkage:
        """Classify a support document's shipment relationship."""

        if applicability == DocumentLinkApplicability.UNLINKED:
            return DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
        if record.document_type in {
            DocumentType.CUSTOMS_DECLARATION,
            DocumentType.TEMPORARY_STORAGE_DECLARATION,
            DocumentType.TRANSIT_DECLARATION,
            DocumentType.TRANSIT_ITEM_LIST,
            DocumentType.SERVICE_INVOICE,
            DocumentType.PAYMENT_ORDER,
        }:
            return DocumentShipmentLinkage.CUSTOMS_HELPER
        if record.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE:
            return DocumentShipmentLinkage.CURRENT_TRANSPORT_OR_MOVEMENT
        if applicability == DocumentLinkApplicability.LINKED and record.document_type in {
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
        }:
            return DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT
        if DocumentEvidenceUse.TRANSPORT in self._evidence_uses_for_document(record):
            return DocumentShipmentLinkage.CURRENT_TRANSPORT_OR_MOVEMENT
        if shared_goods and not has_strong_link and not shared_quantities:
            return DocumentShipmentLinkage.UPSTREAM_SUPPLIER_CHAIN
        if applicability == DocumentLinkApplicability.NEEDS_REVIEW:
            return DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
        return DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT

    def _evidence_uses_for_document(
        self,
        record: DocumentRecord,
    ) -> list[DocumentEvidenceUse]:
        """Return workflow evidence uses for a linked document role."""

        if record.usable_for:
            policy_uses = document_evidence_uses(record.document_type, record.role)
            return [
                use for use in policy_uses if use in record.usable_for or use == DocumentEvidenceUse.REVIEW_ONLY
            ] or policy_uses
        return document_evidence_uses(record.document_type, record.role)

    def _link_evidence(
        self,
        record: DocumentRecord,
        field_path: str,
    ) -> list[EvidenceProvenance]:
        """Return compact provenance for document-link decisions."""

        if record.provenance:
            return [provenance.model_copy(update={"field_path": field_path}) for provenance in record.provenance[:3]]
        return [
            EvidenceProvenance(
                source_document=record.filename,
                source_type="document_reconciliation",
                field_path=field_path,
                excerpt=record.title or record.document_type.value,
                confidence=record.confidence,
            )
        ]

    def _bundle_reference_tokens(self, bundle: DocumentBundle | None) -> set[str]:
        """Return normalized shared-reference candidates from one bundle."""

        tokens: set[str] = set()
        for text in self._bundle_text_values(bundle):
            for match in self._REFERENCE_TOKEN_RE.finditer(text.upper()):
                token = self._normalise_reference_token(match.group(0))
                if token:
                    tokens.add(token)
        return tokens

    def _invoice_identity(self, bundle: DocumentBundle | None) -> dict[str, str]:
        """Return normalized invoice identity fields used for representation review."""

        if bundle is None:
            return {}
        facts = bundle.declaration_facts

        def fact_value(fact: object | None) -> str:
            value = getattr(fact, "value", None)
            if value in (None, ""):
                return ""
            if isinstance(value, dict):
                value = value.get("parsed_date") or value.get("raw_date") or value
            return re.sub(r"[^A-Z0-9]+", "", str(value).upper())

        line_parts = []
        for line in facts.goods.lines:
            line_parts.append(
                "|".join(
                    (
                        fact_value(line.description),
                        fact_value(line.quantity),
                        fact_value(line.unit),
                        fact_value(line.value),
                    )
                )
            )
        if not line_parts:
            line_parts = [
                "|".join(
                    (
                        re.sub(r"[^A-Z0-9]+", "", candidate.description.upper()),
                        str(candidate.quantity or ""),
                        str(candidate.value or ""),
                    )
                )
                for candidate in bundle.goods_candidates
            ]
        line_fingerprint = hashlib.sha256("\n".join(sorted(line_parts)).encode()).hexdigest() if any(line_parts) else ""
        return {
            "invoice_number": fact_value(facts.invoice.invoice_number or facts.reference_numbers.invoice_number),
            "seller": fact_value(facts.parties.seller),
            "buyer": fact_value(facts.parties.buyer),
            "currency": fact_value(facts.currencies.transaction_currency),
            "amount": fact_value(facts.invoice.total_amount or facts.invoice.goods_value),
            "date": fact_value(facts.invoice.invoice_date),
            "line_fingerprint": line_fingerprint,
        }

    def _bundle_item_identifiers(self, bundle: DocumentBundle | None) -> set[str]:
        """Return item-level identifiers such as VINs or serials."""

        identifiers: set[str] = set()
        for text in self._bundle_text_values(bundle):
            for match in self._VIN_RE.finditer(text.upper()):
                identifiers.add(match.group(0).upper())
        return identifiers

    def _bundle_goods_tokens(self, bundle: DocumentBundle | None) -> set[str]:
        """Return significant goods-description tokens from one bundle."""

        if bundle is None:
            return set()
        tokens: set[str] = set()
        for candidate in bundle.goods_candidates:
            tokens.update(self._significant_word_tokens(candidate.description))
        for line in bundle.declaration_facts.goods.lines:
            if line.description is not None:
                tokens.update(self._significant_word_tokens(str(line.description.value or "")))
        for fact in (*bundle.declaration_facts.all_facts(), *bundle.declaration_facts.alternatives):
            if not fact.key.startswith("goods."):
                continue
            tokens.update(self._significant_word_tokens(str(fact.value or "")))
            for anchor in fact.anchors:
                tokens.update(self._significant_word_tokens(anchor.excerpt))
        return tokens

    def _bundle_party_tokens(self, bundle: DocumentBundle | None) -> set[str]:
        """Return significant party-name tokens from one bundle."""

        if bundle is None:
            return set()
        tokens: set[str] = set()
        for fact in bundle.declaration_facts.parties.facts():
            tokens.update(self._significant_word_tokens(str(fact.value or "")))
        return tokens

    def _bundle_date_tokens(self, bundle: DocumentBundle | None) -> set[str]:
        """Return normalized invoice/shipment date tokens from one bundle."""

        if bundle is None:
            return set()
        dates: set[str] = set()
        for fact in (
            bundle.declaration_facts.invoice.invoice_date,
            bundle.declaration_facts.shipment.shipment_date,
        ):
            if fact is not None and fact.value:
                dates.add(re.sub(r"\D", "", str(fact.value)))
        return {date for date in dates if len(date) >= 6}

    def _bundle_quantity_tokens(self, bundle: DocumentBundle | None) -> set[str]:
        """Return normalized quantity and weight tokens from one bundle."""

        tokens: set[str] = set()
        for text in self._bundle_text_values(bundle):
            for match in self._QUANTITY_RE.finditer(text):
                token = self._quantity_match_token(match.group("amount"), match.group("unit"))
                if token is not None:
                    tokens.add(token)
        return tokens

    def _quantity_match_token(self, raw_amount: str, raw_unit: str) -> str | None:
        """Convert a matched weight/quantity expression into a stable kg token."""

        amount = self._parse_quantity_amount(raw_amount, raw_unit)
        if amount is None:
            return None
        unit = raw_unit.casefold().replace(" ", "")
        multiplier = 1000.0 if unit in {"mt", "m/t", "t"} or "ton" in unit else 1.0
        kilograms = round(amount * multiplier)
        if kilograms <= 0:
            return None
        return f"kg:{kilograms}"

    def _parse_quantity_amount(self, raw_amount: str, raw_unit: str) -> float | None:
        """Parse a localized numeric quantity with unit-aware separator handling."""

        compact = raw_amount.strip().replace(" ", "")
        if not compact:
            return None
        unit = raw_unit.casefold().replace(" ", "")
        is_tonne_unit = unit in {"mt", "m/t", "t"} or "ton" in unit
        try:
            if "," in compact and "." in compact:
                if compact.rfind(".") > compact.rfind(","):
                    return float(compact.replace(",", ""))
                return float(compact.replace(".", "").replace(",", "."))
            if "," in compact:
                parts = compact.split(",")
                if len(parts[-1]) == 3 and not is_tonne_unit:
                    return float("".join(parts))
                return float(compact.replace(",", "."))
            if "." in compact:
                parts = compact.split(".")
                if len(parts[-1]) == 3 and not is_tonne_unit:
                    return float("".join(parts))
                return float(compact)
            return float(compact)
        except ValueError:
            return None

    def _bundle_text_values(self, bundle: DocumentBundle | None) -> list[str]:
        """Collect concise text values and excerpts from a document bundle."""

        if bundle is None:
            return []
        values: list[str] = []
        for record in bundle.documents:
            values.extend([record.filename, record.title])
            for provenance in record.provenance:
                values.append(provenance.excerpt)
            for fact in record.facts:
                values.append(str(fact.value or ""))
                values.extend(provenance.excerpt for provenance in fact.provenance)
        for candidate in bundle.goods_candidates:
            values.append(candidate.description)
            values.extend(provenance.excerpt for provenance in candidate.provenance)
        for fact in bundle.declaration_facts.all_facts():
            values.append(str(fact.value or ""))
            values.extend(anchor.excerpt for anchor in fact.anchors)
        for fact in bundle.declaration_facts.alternatives:
            values.append(str(fact.value or ""))
            values.extend(anchor.excerpt for anchor in fact.anchors)
        return [value for value in values if value]

    def _normalise_reference_token(self, token: str) -> str | None:
        """Normalize a candidate shipment reference token."""

        normalized = re.sub(r"[^A-Z0-9]", "", token.upper())
        if len(normalized) < 6:
            return None
        if normalized.isdigit() or normalized.isalpha():
            return None
        if normalized in {"INVOICE", "COMMERCIAL", "ORIGINAL", "PAYMENT"}:
            return None
        return normalized

    def _significant_word_tokens(self, text: str) -> set[str]:
        """Return normalized non-generic word tokens."""

        stop_words = {
            "commercial",
            "invoice",
            "original",
            "export",
            "import",
            "goods",
            "product",
            "details",
            "amount",
            "value",
            "party",
            "seller",
            "buyer",
            "transport",
            "freight",
            "rechnung",
        }
        return {token.casefold() for token in self._WORD_TOKEN_RE.findall(text) if token.casefold() not in stop_words}
