# ruff: noqa
"""Shipment-level merge and primary document selection helpers."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal

from customs_assistant.batch.document_intelligence.entity_graph import (
    ChargeAllocationResult,
    EntityConflict,
    EntityConflictCandidate,
    EntityGraphLink,
    EntityLinkObservation,
    GraphEntity,
    GraphEntityType,
    LinkDecision,
    allocate_charge,
)

from customs_assistant.batch.document_intelligence.conflicts import normalize_conflict_value
from customs_assistant.batch.document_intelligence.measurement_promotion import (
    promote_measurement_families,
)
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
    CURRENT_SHIPMENT_LINKAGES,
    DocumentOriginEvidence,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
    InsuranceAmountSemanticLevel,
    InsuranceInclusionDecision,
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
from customs_assistant.core.money import normalize_iso_currency_code
from customs_assistant.core.observations import ExactCustomsNumber
from customs_assistant.observability import record_metric_tag

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ReconciledChargeEvidence:
    """Exact source-attributable valuation charge prepared for graph wiring."""

    source_document_id: str
    field_key: str
    amount: ExactCustomsNumber
    source_coordinates: tuple[str, ...]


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

        inputs_by_record: dict[int, DocumentInput] = {}
        bundles_by_record: dict[int, DocumentBundle] = {}
        for document, bundle in zip(inputs, child_bundles, strict=False):
            for child_record in bundle.documents:
                inputs_by_record[id(child_record)] = document
                bundles_by_record[id(child_record)] = bundle

        def source_input(record: DocumentRecord) -> DocumentInput | None:
            return inputs_by_record.get(id(record))

        def source_bundle(record: DocumentRecord) -> DocumentBundle | None:
            return bundles_by_record.get(id(record))

        for record in records:
            self._set_primary_invoice_selection_trace(record, None, [], "")
        explicit_primary_records = [
            record
            for record in records
            if (source_document := source_input(record)) is not None
            and source_document.is_primary
            and not self._document_input_has_material_triage_disagreement(source_document)
            and record.document_type == DocumentType.COMMERCIAL_INVOICE
            and record.role == DocumentRole.PRIMARY_GOODS_INVOICE
        ]
        if len(explicit_primary_records) == 1:
            score, reasons = self._primary_invoice_evidence_score(
                explicit_primary_records[0],
                source_input(explicit_primary_records[0]),
                source_bundle(explicit_primary_records[0]),
            )
            self._set_primary_invoice_selection_trace(
                explicit_primary_records[0],
                score,
                reasons,
                "selected_explicit_user_choice",
            )
            explicit_primary_records[0].primary_invoice_rejected_candidate_ids = (
                self._primary_invoice_rejected_candidate_ids(
                    records,
                    selected=explicit_primary_records[0],
                )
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
                    source_input(record),
                    source_bundle(record),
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
        if any(document.is_primary for document in inputs):
            explicit_record = next(
                (
                    record
                    for record in records
                    if (source_document := source_input(record)) is not None and source_document.is_primary
                ),
                None,
            )
            self._emit_primary_selection_event(
                "primary_not_found_non_commercial_marked",
                commercial_invoice_count=0,
                selected_role=explicit_record.role.value if explicit_record else "",
                selected_document_type=explicit_record.document_type.value if explicit_record else "",
            )
            return None

        explicit_intent_records = [
            record
            for record in records
            if (source_document := source_input(record)) is not None
            and source_document.primary_selection_intent
        ]
        if explicit_intent_records:
            eligible_intent_records = [
                record
                for record in explicit_intent_records
                if record.document_type == DocumentType.COMMERCIAL_INVOICE
                and record.role == DocumentRole.PRIMARY_GOODS_INVOICE
                and not self._primary_invoice_candidate_exclusion_reason(
                    record,
                    source_input(record),
                )
            ]
            if len(eligible_intent_records) == 1:
                selected_record = eligible_intent_records[0]
                for record in explicit_intent_records:
                    if record is selected_record:
                        continue
                    exclusion_reason = self._primary_invoice_candidate_exclusion_reason(
                        record,
                        source_input(record),
                    )
                    if exclusion_reason:
                        self._set_primary_invoice_selection_trace(
                            record,
                            None,
                            ["explicit_primary_selection", exclusion_reason],
                            f"not_candidate_{exclusion_reason}",
                        )
                score, reasons = self._primary_invoice_evidence_score(
                    selected_record,
                    source_input(selected_record),
                    source_bundle(selected_record),
                )
                self._set_primary_invoice_selection_trace(
                    selected_record,
                    score,
                    ["explicit_primary_selection", *reasons],
                    "selected_explicit_user_choice",
                )
                selected_record.primary_invoice_rejected_candidate_ids = (
                    self._primary_invoice_rejected_candidate_ids(
                        records,
                        selected=selected_record,
                    )
                )
                self._emit_primary_selection_event(
                    "primary_selected_explicit_user_choice",
                    commercial_invoice_count=sum(
                        1 for record in records if record.document_type == DocumentType.COMMERCIAL_INVOICE
                    ),
                    selected_document_type=selected_record.document_type.value,
                    selected_role=selected_record.role.value,
                )
                return selected_record
            if len(eligible_intent_records) > 1:
                for record in eligible_intent_records:
                    score, reasons = self._primary_invoice_evidence_score(
                        record,
                        source_input(record),
                        source_bundle(record),
                    )
                    self._set_primary_invoice_selection_trace(
                        record,
                        score,
                        ["explicit_primary_selection", *reasons],
                        "rejected_multiple_explicit_primary_candidates",
                    )
                self._emit_primary_selection_event(
                    "primary_not_found_multiple_explicit_ci_requires_review",
                    commercial_invoice_count=len(eligible_intent_records),
                )
                return None
            for record in explicit_intent_records:
                document_input = source_input(record)
                exclusion_reason = self._primary_invoice_candidate_exclusion_reason(
                    record,
                    document_input,
                )
                score, reasons = self._primary_invoice_evidence_score(
                    record,
                    document_input,
                    source_bundle(record),
                )
                self._set_primary_invoice_selection_trace(
                    record,
                    score,
                    ["explicit_primary_selection", exclusion_reason or "not_eligible_primary_goods_invoice", *reasons],
                    "rejected_explicit_primary_ineligible",
                )
                record.primary_invoice_rejected_candidate_ids = (
                    self._primary_invoice_rejected_candidate_ids(records, selected=record)
                )
            self._emit_primary_selection_event(
                "primary_not_found_invalid_explicit_selection_requires_review",
                commercial_invoice_count=sum(
                    1 for record in records if record.document_type == DocumentType.COMMERCIAL_INVOICE
                ),
            )
            return None

        scored_candidates: list[tuple[float, DocumentRecord, list[str]]] = []
        for record in records:
            exclusion_reason = self._primary_invoice_candidate_exclusion_reason(
                record,
                source_input(record),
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
                source_input(record),
                source_bundle(record),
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
                "selected_strongest_evidence" if record is top_record else "rejected_weak_evidence",
            )
        top_record.primary_invoice_rejected_candidate_ids = (
            self._primary_invoice_rejected_candidate_ids(
                [record for _score, record, _reasons in scored_candidates],
                selected=top_record,
            )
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
            explicit_records = self._legacy_explicit_primary_records(
                commercial,
                inputs,
            )
            if len(explicit_records) == 1:
                self._emit_primary_selection_event(
                    "primary_selected_explicit_user_choice",
                    commercial_invoice_count=len(commercial),
                )
                return explicit_records[0]
            self._emit_primary_selection_event(
                "primary_not_found_multiple_ci_requires_review",
                commercial_invoice_count=len(commercial),
            )
            return None
        explicit_records = self._legacy_explicit_primary_records(records, inputs)
        if len(explicit_records) == 1:
            record = explicit_records[0]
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
        if any(document.is_primary for document in inputs):
            self._emit_primary_selection_event(
                "primary_not_found_multiple_explicit_candidates_requires_review",
                commercial_invoice_count=0,
            )
            return None
        self._emit_primary_selection_event(
            "primary_not_found_missing_ci",
            commercial_invoice_count=0,
        )
        return None

    @staticmethod
    def _legacy_explicit_primary_records(
        records: Sequence[DocumentRecord],
        inputs: Sequence[DocumentInput],
    ) -> list[DocumentRecord]:
        """Resolve a legacy primary hint by stable ID or unique display alias."""

        selected: list[DocumentRecord] = []
        filename_counts: dict[str, int] = {}
        for record in records:
            filename_counts[record.filename] = filename_counts.get(record.filename, 0) + 1
        for document in inputs:
            if not document.is_primary:
                continue
            stable_id = (
                document.segment_id
                or (
                    f"upload:{document.source_file_id}:pages:" + "-".join(str(page) for page in document.page_range)
                    if document.source_file_id is not None and document.page_range
                    else ""
                )
                or (f"upload:{document.source_file_id}" if document.source_file_id is not None else "")
                or (f"upload:{document.file_id}" if document.file_id is not None else "")
            )
            if stable_id:
                matches = [record for record in records if stable_id in {record.document_id, record.segment_id}]
            elif filename_counts.get(document.filename) == 1:
                matches = [record for record in records if record.filename == document.filename]
            else:
                matches = []
            if len(matches) == 1 and all(existing is not matches[0] for existing in selected):
                selected.append(matches[0])
        return selected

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
        triage_gate_reason = self._primary_invoice_triage_gate_reason(document_input)
        if triage_gate_reason:
            return triage_gate_reason
        if self._document_input_has_material_triage_disagreement(document_input):
            return "material_triage_disagreement"
        if (
            document_input is not None
            and document_input.reviewer_confirmed
            and record.role != DocumentRole.PRIMARY_GOODS_INVOICE
        ):
            return "reviewer_selected_support_role"
        return ""

    @staticmethod
    def _primary_invoice_triage_gate_reason(
        document_input: DocumentInput | None,
    ) -> str:
        """Return the unresolved page-triage gate that bars auto-selection."""

        if document_input is None or document_input.reviewer_confirmed:
            return ""
        if document_input.triage_needs_human_review:
            return "triage_requires_human_review"
        config = get_config()
        if (
            document_input.triage_confidence is not None
            and document_input.triage_confidence < config.triage_confidence_threshold
        ):
            return "triage_confidence_below_threshold"
        if (
            document_input.triage_candidate_margin is not None
            and document_input.triage_candidate_margin <= config.triage_ambiguity_margin
        ):
            return "triage_candidate_margin_too_small"
        return ""

    @staticmethod
    def _document_input_has_material_triage_disagreement(
        document_input: DocumentInput | None,
    ) -> bool:
        """Return whether unresolved triage disagreement bars auto-selection."""

        if document_input is None or document_input.reviewer_confirmed:
            return False
        material_scopes = {"family", "role", "legal_use"}
        if any(scope in material_scopes for scope in document_input.triage_disagreement_scope):
            return True
        return any(
            any(scope in material_scopes for scope in audit.disagreement_scope)
            for audit in document_input.triage_audits
        )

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
        if "explicit" in decision:
            record.primary_invoice_selection_source = "explicit_reviewer_selection"
        elif decision:
            record.primary_invoice_selection_source = "deterministic_evidence"
        else:
            record.primary_invoice_selection_source = ""
        record.primary_invoice_rejected_candidate_ids = []

    @staticmethod
    def _primary_invoice_rejected_candidate_ids(
        records: Sequence[DocumentRecord],
        *,
        selected: DocumentRecord,
    ) -> list[str]:
        """Return stable non-selected document identities for selection audit."""

        return sorted(
            {
                record.document_id or record.segment_id or record.filename
                for record in records
                if record is not selected and (record.document_id or record.segment_id or record.filename)
            }
        )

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
        primary_id = primary_record.document_id or primary_record.segment_id
        included: list[PrimaryInvoiceScopeSegment] = []
        for record in records:
            if record.role == DocumentRole.IGNORE:
                continue
            if (
                record.primary_invoice_selection_decision == "not_candidate_image_only"
                or record.primary_invoice_selection_decision == "not_candidate_material_triage_disagreement"
                or record.primary_invoice_selection_decision.startswith("not_candidate_triage_")
            ):
                continue
            if record.document_type not in {
                DocumentType.COMMERCIAL_INVOICE,
                DocumentType.CREDIT_NOTE,
            }:
                continue
            record_id = record.document_id or record.segment_id
            same_record = record is primary_record or bool(primary_id and record_id == primary_id)
            if source_file_id is not None:
                same_parent = record.source_file_id == source_file_id
            elif primary_id and record_id:
                same_parent = same_record
            else:
                same_parent = same_record or bool(
                    parent_filename and (record.parent_filename or record.filename) == parent_filename
                )
            if not same_parent:
                continue
            if same_record:
                included_for = "primary_invoice"
            elif record.document_type == DocumentType.CREDIT_NOTE:
                included_for = "valuation_adjustment"
            else:
                included_for = "invoice_continuation"
            included.append(
                PrimaryInvoiceScopeSegment(
                    document_id=record_id,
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
                    provenance.source_document_id or provenance.source_segment_id or provenance.source_document,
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
        fallback_identity = fallback_index if not source_rows and not representation_ids else None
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
    def _source_policy_maps(
        records: Iterable[DocumentRecord],
    ) -> tuple[dict[str, DocumentType], dict[str, DocumentRole]]:
        """Return stable-ID policy maps with unique-filename legacy aliases."""

        record_list = list(records)
        filename_counts: dict[str, int] = {}
        stable_id_counts: dict[str, int] = {}
        for record in record_list:
            if record.filename:
                filename_counts[record.filename] = filename_counts.get(record.filename, 0) + 1
            for stable_id in {record.document_id, record.segment_id} - {""}:
                stable_id_counts[stable_id] = stable_id_counts.get(stable_id, 0) + 1
        source_types: dict[str, DocumentType] = {}
        source_roles: dict[str, DocumentRole] = {}
        for record in record_list:
            keys = {key for key in (record.document_id, record.segment_id) if key and stable_id_counts.get(key) == 1}
            if record.filename and not keys and filename_counts.get(record.filename) == 1:
                keys.add(record.filename)
            for key in keys:
                source_types[key] = record.document_type
                source_roles[key] = record.role
        return source_types, source_roles

    @staticmethod
    def _goods_candidate_has_authoritative_source(
        candidate: GoodsLineCandidate,
        source_types_by_document: dict[str, DocumentType],
        source_roles_by_document: dict[str, DocumentRole],
    ) -> bool:
        """Return whether a candidate can contribute to declaration goods."""

        source_references = [
            (
                provenance.source_document_id or provenance.source_segment_id or provenance.source_document,
                provenance.source_document,
            )
            for provenance in candidate.provenance
            if provenance.source_document_id or provenance.source_segment_id or provenance.source_document
        ]
        if not source_references:
            return source_authority_for_field(
                "goods.description",
                candidate.source_document_type,
                DocumentRole.UNKNOWN,
            ).selectable
        return any(
            source_authority_for_field(
                "goods.description",
                source_types_by_document.get(source_key, DocumentType.UNKNOWN),
                source_roles_by_document.get(source_key, DocumentRole.UNKNOWN),
                source_document=source_document,
            ).selectable
            for source_key, source_document in source_references
        )

    def _merge_valuation_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> ValuationEvidence:
        """Merge valuation evidence from document-level bundles."""

        evidence = ValuationEvidence()
        missing_seen: set[str] = set()
        source_types_by_document, source_roles_by_document = self._source_policy_maps(
            record for bundle in bundles for record in bundle.documents
        )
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
            evidence.insurance_documents.extend(
                item.model_copy(deep=True) for item in bundle.valuation_evidence.insurance_documents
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

        provenance = fact.provenance[0] if fact.provenance else None
        source_key = (
            provenance.source_document_id or provenance.source_segment_id or provenance.source_document
            if provenance is not None
            else ""
        )
        source_document = provenance.source_document if provenance is not None else ""
        authority = source_authority_for_field(
            field_key,
            source_types_by_document.get(source_key, DocumentType.UNKNOWN),
            source_roles_by_document.get(source_key, DocumentRole.UNKNOWN),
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
            provenance = fact.provenance[0] if fact.provenance else None
            source_key = (
                provenance.source_document_id or provenance.source_segment_id or provenance.source_document
                if provenance is not None
                else ""
            )
            source_document = provenance.source_document if provenance is not None else ""
            authority = source_authority_for_field(
                field_key,
                source_types_by_document.get(source_key, DocumentType.UNKNOWN),
                source_roles_by_document.get(source_key, DocumentRole.UNKNOWN),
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
        source_types_by_document, source_roles_by_document = self._source_policy_maps(
            record for bundle in bundles for record in bundle.documents
        )
        proof_keys: set[tuple[str, str, str]] = set()
        for bundle in bundles:
            origin = bundle.origin_evidence
            for proof in origin.proofs:
                source_document = self._origin_proof_source_document(proof.document_reference)
                source_key = source_document
                if len(bundle.documents) == 1:
                    source_record = bundle.documents[0]
                    if not source_document or source_document == source_record.filename:
                        source_key = source_record.document_id or source_record.segment_id or source_record.filename
                source_document_type = source_types_by_document.get(
                    source_key,
                    DocumentType.UNKNOWN,
                )
                uses = document_field_evidence_uses(
                    source_document_type,
                    "origin.proof_type",
                    value=proof.value,
                    role=source_roles_by_document.get(source_key, DocumentRole.UNKNOWN),
                )
                embedded_declaration = (
                    source_document_type in {
                        DocumentType.PACKING_LIST, DocumentType.CERTIFICATE_OF_ANALYSIS,
                        DocumentType.CERTIFICATE_OF_QUALITY, DocumentType.INSPECTION_CERTIFICATE,
                    }
                    and source_roles_by_document.get(source_key) != DocumentRole.IGNORE
                    and proof.evidence_type in {"statement_on_origin", "origin_declaration", "exporter_authorization", "rex"}
                    and any(candidate.evidence_type in {"statement_on_origin", "origin_declaration"}
                            for candidate in origin.proofs)
                )
                if DocumentEvidenceUse.ORIGIN not in uses and not embedded_declaration:
                    continue
                key = (
                    proof.evidence_type,
                    (proof.value or "").casefold(),
                    proof.document_reference or "",
                )
                if key in proof_keys:
                    continue
                retained = proof.model_copy(deep=True)
                if embedded_declaration:
                    retained.status = "needs_review"
                evidence.proofs.append(retained)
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
        return document_reference.split(" field=", 1)[0].strip()

    def _merge_transport_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> TransportEvidence:
        """Merge transport evidence from document-level bundles."""

        evidence = TransportEvidence()
        source_types_by_document, source_roles_by_document = self._source_policy_maps(
            record for bundle in bundles for record in bundle.documents
        )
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
        overwrite_missing: bool = False,
    ) -> None:
        """Align legacy evidence containers with merged declaration facts.

        Args:
            declaration_facts: Source-prioritized declaration facts.
            valuation_evidence: Valuation evidence to update in place.
            origin_evidence: Origin evidence to update in place.
            transport_evidence: Transport evidence to update in place.
            overwrite_missing: When true, clear evidence fields whose
                declaration facts were demoted after consignment linking.

        Returns:
            None.
        """

        if declaration_facts.invoice.goods_value is not None:
            valuation_evidence.goods_value = declaration_facts.invoice.goods_value.to_evidence_fact()
        elif overwrite_missing:
            valuation_evidence.goods_value = None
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
        elif overwrite_missing:
            transport_evidence.route_from = None
        if declaration_facts.transport.route_to is not None:
            transport_evidence.route_to = declaration_facts.transport.route_to.to_evidence_fact()
        elif overwrite_missing:
            transport_evidence.route_to = None

    def _merge_declaration_facts(
        self,
        bundles: list[DocumentBundle],
        *,
        primary_invoice_scope: PrimaryInvoiceScope | None = None,
    ) -> DeclarationFactBundle:
        """Merge declaration facts from document-level bundles."""

        merged = DeclarationFactBundle()
        records = [record for bundle in bundles for record in bundle.documents]
        source_types_by_document, source_roles_by_document = self._source_policy_maps(records)
        primary_source_documents = self._primary_source_documents_from_scope(
            primary_invoice_scope,
            records,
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
                    primary_source_documents,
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
            for rejection in declaration.logistics_rejections:
                if rejection not in merged.logistics_rejections:
                    merged.logistics_rejections.append(rejection.model_copy(deep=True))

            for record in declaration.invoice.amount_records:
                source_document = self._anchor_source_key(record.amount.anchors[0] if record.amount.anchors else None)
                if primary_source_documents and source_document not in primary_source_documents:
                    continue
                if not any(existing.record_id == record.record_id for existing in merged.invoice.amount_records):
                    merged.invoice.amount_records.append(record.model_copy(deep=True))

            for row in declaration.packages.rows:
                if not self._package_row_has_authoritative_source(
                    row,
                    source_types_by_document,
                    source_roles_by_document,
                ):
                    continue
                if not any(existing.row_id == row.row_id for existing in merged.packages.rows):
                    merged.packages.rows.append(row.model_copy(deep=True))

            for route_leg in declaration.transport.route_legs:
                existing = next(
                    (item for item in merged.transport.route_legs if item.leg_id == route_leg.leg_id),
                    None,
                )
                if existing is None:
                    merged.transport.route_legs.append(route_leg.model_copy(deep=True))
                elif existing.model_dump() != route_leg.model_dump():
                    merged.conflicts.append(
                        EvidenceConflict(
                            field_key="transport.route_legs",
                            values=[existing.leg_id, route_leg.leg_id],
                            explanation=("The same route-leg identifier has contradictory scope or location evidence."),
                        )
                    )

            for container_fact in declaration.transport.container_numbers:
                normalized = str(container_fact.value).strip().upper()
                if not any(
                    str(existing.value).strip().upper() == normalized
                    and self._anchor_source_key(existing.anchors[0] if existing.anchors else None)
                    == self._anchor_source_key(
                        container_fact.anchors[0] if container_fact.anchors else None
                    )
                    for existing in merged.transport.container_numbers
                ):
                    merged.transport.container_numbers.append(
                        container_fact.model_copy(deep=True)
                    )

        merged.transport.route_legs.sort(key=lambda item: (item.sequence, item.leg_id))
        merged.transport.container_numbers.sort(
            key=lambda fact: (
                str(fact.value).strip().upper(),
                self._anchor_source_key(fact.anchors[0] if fact.anchors else None),
            )
        )
        distinct_container_values = {
            str(fact.value).strip().upper()
            for fact in merged.transport.container_numbers
        }
        if len(distinct_container_values) != 1:
            merged.transport.container_number = None
            merged.reference_numbers.container_number = None

        self._resolve_package_totals(merged)
        if (
            len(
                {
                    str(row.container_number.value).strip().upper()
                    for row in merged.packages.rows
                    if row.container_number is not None and row.semantic_level.value in {"line", "document_total"}
                }
            )
            > 1
        ):
            merged.conflicts = [
                conflict for conflict in merged.conflicts if conflict.field_key != "transport.container_number"
            ]

        self._attach_declaration_conflicts(merged, merged.conflicts)
        promote_measurement_families(merged)
        return merged

    @staticmethod
    def _package_row_has_authoritative_source(
        row: PackageContainerRow,
        source_types_by_document: dict[str, DocumentType],
        source_roles_by_document: dict[str, DocumentRole],
    ) -> bool:
        """Return whether a package row comes from an eligible packet document."""

        facts = row.facts()
        anchor = facts[0].anchors[0] if facts and facts[0].anchors else None
        source_document = ReconcilerMergingMixin._anchor_source_key(anchor)
        if source_roles_by_document.get(source_document) == DocumentRole.IGNORE:
            return False
        return source_types_by_document.get(source_document) in {
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.PACKING_LIST,
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.BILL_OF_LADING,
            DocumentType.SEA_WAYBILL,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
        }

    @staticmethod
    def _declaration_goods_line_has_authoritative_source(
        line: DeclarationGoodsLine,
        source_types_by_document: dict[str, DocumentType],
        source_roles_by_document: dict[str, DocumentRole],
        primary_source_documents: set[str] | None = None,
    ) -> bool:
        """Return whether the row itself is evidenced by the primary invoice."""

        line_authority_facts = (line.description, line.quantity, line.value)
        for fact in line_authority_facts:
            if fact is None:
                continue
            anchor = fact.anchors[0] if fact.anchors else None
            source_key = ReconcilerMergingMixin._anchor_source_key(anchor)
            source_document = anchor.source_document if anchor is not None else ""
            authority = source_authority_for_field(
                fact.key,
                source_types_by_document.get(source_key, DocumentType.UNKNOWN),
                source_roles_by_document.get(source_key, DocumentRole.UNKNOWN),
                source_document=source_document,
                primary_source_documents=primary_source_documents,
            )
            if authority.selectable:
                return True
        return False

    @staticmethod
    def _primary_source_documents_from_scope(
        primary_invoice_scope: PrimaryInvoiceScope | None,
        records: Sequence[DocumentRecord],
    ) -> set[str]:
        """Return stable IDs plus unambiguous legacy aliases in primary scope."""

        primary_records = [
            record
            for record in records
            if record.document_type == DocumentType.COMMERCIAL_INVOICE
            and record.role == DocumentRole.PRIMARY_GOODS_INVOICE
        ]
        if len(primary_records) != 1:
            return set()
        scoped = ReconcilerMergingMixin._invoice_records_for_scope(
            records,
            primary_records[0],
            primary_invoice_scope,
        )
        filename_counts: dict[str, int] = {}
        for record in records:
            if record.filename:
                filename_counts[record.filename] = filename_counts.get(record.filename, 0) + 1
        source_keys: set[str] = set()
        for record in scoped:
            source_keys.update(key for key in (record.document_id, record.segment_id) if key)
            if (
                record.filename
                and not (record.document_id or record.segment_id)
                and filename_counts.get(record.filename) == 1
            ):
                source_keys.add(record.filename)
        return source_keys

    @staticmethod
    def _invoice_records_for_scope(
        records: Sequence[DocumentRecord],
        primary_record: DocumentRecord,
        primary_invoice_scope: PrimaryInvoiceScope | None,
    ) -> list[DocumentRecord]:
        """Resolve reviewed invoice segments and fail closed on ambiguous names."""

        primary_id = primary_record.document_id or primary_record.segment_id
        scoped = [primary_record]
        if primary_invoice_scope is None:
            return scoped
        for segment in primary_invoice_scope.included_segments:
            if segment.document_type != DocumentType.COMMERCIAL_INVOICE:
                continue
            if segment.document_id:
                candidates = [
                    record
                    for record in records
                    if record is not primary_record
                    and (record.document_id or record.segment_id) == segment.document_id
                    and record.document_type == DocumentType.COMMERCIAL_INVOICE
                ]
            else:
                candidates = [
                    record
                    for record in records
                    if record is not primary_record
                    and (record.document_id or record.segment_id) != primary_id
                    and record.document_type == DocumentType.COMMERCIAL_INVOICE
                    and record.filename == segment.filename
                    and (not segment.parent_filename or record.parent_filename == segment.parent_filename)
                    and (not segment.page_range or record.page_range == segment.page_range)
                    and (
                        primary_record.source_file_id is None or record.source_file_id == primary_record.source_file_id
                    )
                ]
            if len(candidates) == 1 and candidates[0] not in scoped:
                scoped.append(candidates[0])
        return scoped

    @staticmethod
    def _anchor_source_key(anchor: DeclarationSourceAnchor | None) -> str:
        """Return the stable authority key for an anchor, if available."""

        if anchor is None:
            return ""
        return anchor.source_document_id or anchor.source_segment_id or anchor.source_document

    @staticmethod
    def _declaration_fact_dedup_key(fact: DeclarationFact) -> tuple[str, str, str]:
        """Return a set-backed deduplication key for declaration alternatives."""

        normalized = normalize_conflict_value(fact.key, fact.value)
        source = ReconcilerMergingMixin._anchor_source_key(fact.anchors[0] if fact.anchors else None)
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
                if field_key.startswith(("package.", "transport.")) and result.selected_fact is not None:
                    selected_key = self._declaration_fact_dedup_key(result.selected_fact)
                    if not any(
                        self._declaration_fact_dedup_key(existing) == selected_key
                        for existing in declaration_bundle.alternatives
                    ):
                        declaration_bundle.alternatives.append(
                            result.selected_fact.model_copy(deep=True)
                        )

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
        records_by_id = {
            identifier: record
            for record in records
            for identifier in (record.document_id, record.segment_id)
            if identifier
        }
        filename_counts: dict[str, int] = {}
        for record in records:
            if record.filename:
                filename_counts[record.filename] = filename_counts.get(record.filename, 0) + 1
        records_by_filename = {
            record.filename: record
            for record in records
            if record.filename
            and not (record.document_id or record.segment_id)
            and filename_counts[record.filename] == 1
        }
        links_by_source_id = {link.source_entity_id: link for link in entity_links}

        def link_for(record: DocumentRecord) -> EntityGraphLink | None:
            return links_by_source_id.get(record.document_id or record.segment_id)

        def record_for(
            source_document_id: str,
            source_document: str,
        ) -> DocumentRecord | None:
            if source_document_id:
                return records_by_id.get(source_document_id)
            return records_by_filename.get(source_document)

        seen: set[tuple[str, str, str, str, str]] = set()

        def add_item(item: SupportingDocumentEvidenceItem) -> None:
            key = (
                item.kind,
                item.field_key,
                item.source_document_id or item.source_document,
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
                for source_document_id, source_document in self._candidate_source_references(candidate):
                    record = record_for(source_document_id, source_document)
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
                for source_document_id, source_document in self._fact_source_references(fact):
                    record = record_for(source_document_id, source_document)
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
                record = record_for(item.source_document_id, item.source_document)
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

        if primary_record is not None:
            record_id = record.document_id or record.segment_id
            primary_id = primary_record.document_id or primary_record.segment_id
            if record_id and primary_id:
                if record_id == primary_id:
                    return False
            elif record is primary_record:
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
            source_document_id=record.document_id or record.segment_id,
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
        record_id = record.document_id or record.segment_id
        provenance = (
            [
                anchor.to_provenance()
                for anchor in fact.anchors
                if record_id
                and record_id
                in {
                    anchor.source_document_id,
                    anchor.source_segment_id,
                }
            ]
            or [
                anchor.to_provenance()
                for anchor in fact.anchors
                if not (anchor.source_document_id or anchor.source_segment_id)
                and anchor.source_document == record.filename
            ]
            or [anchor.to_provenance() for anchor in fact.anchors]
        )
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
            source_document_id=record_id,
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
        record_id = record.document_id or record.segment_id
        candidate_provenance = (
            [
                provenance
                for provenance in candidate.provenance
                if record_id
                and record_id
                in {
                    provenance.source_document_id,
                    provenance.source_segment_id,
                }
            ]
            or [
                provenance
                for provenance in candidate.provenance
                if not (provenance.source_document_id or provenance.source_segment_id)
                and provenance.source_document == record.filename
            ]
            or list(candidate.provenance)
        )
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
            source_document_id=record_id,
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
                "source_document": record.filename,
                "source_document_id": record.document_id or record.segment_id,
                "provenance": [
                    provenance.model_copy(
                        update={
                            "source_document": record.filename,
                            "source_document_id": (record.document_id or record.segment_id),
                            "source_segment_id": (record.segment_id or provenance.source_segment_id),
                        }
                    )
                    for provenance in item.provenance
                ],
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
    def _candidate_source_references(
        candidate: GoodsLineCandidate,
    ) -> list[tuple[str, str]]:
        """Return immutable ID/display-name pairs referenced by a candidate."""

        sources: list[tuple[str, str]] = []
        for provenance in candidate.provenance:
            reference = (
                provenance.source_document_id or provenance.source_segment_id,
                provenance.source_document,
            )
            if any(reference) and reference not in sources:
                sources.append(reference)
        return sources

    @staticmethod
    def _fact_source_references(
        fact: DeclarationFact,
    ) -> list[tuple[str, str]]:
        """Return immutable ID/display-name pairs referenced by a fact."""

        sources: list[tuple[str, str]] = []
        for anchor in fact.anchors:
            reference = (
                anchor.source_document_id or anchor.source_segment_id,
                anchor.source_document,
            )
            if any(reference) and reference not in sources:
                sources.append(reference)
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
            return [
                provenance.model_copy(
                    update={
                        "field_path": field_key,
                        "source_document_id": (
                            provenance.source_document_id or record.document_id or record.segment_id
                        ),
                    }
                )
                for provenance in record.provenance[:3]
            ]
        return [
            EvidenceProvenance(
                source_document=record.filename,
                source_document_id=record.document_id or record.segment_id,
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

    def _build_transaction_graph_scaffold(
        self,
        records: Sequence[DocumentRecord],
        primary_record: DocumentRecord | None,
        declaration_facts: DeclarationFactBundle,
        *,
        primary_invoice_scope: PrimaryInvoiceScope | None,
    ) -> tuple[list[GraphEntity], list[EntityGraphLink]]:
        """Build immutable document, transaction, invoice, and line entities."""

        entities = [
            GraphEntity(
                entity_id=record.document_id or record.segment_id,
                entity_type=(
                    GraphEntityType.TRANSPORT_DOCUMENT
                    if record.document_type
                    in {
                        DocumentType.TRANSPORT_DOCUMENT,
                        DocumentType.BILL_OF_LADING,
                        DocumentType.CMR,
                        DocumentType.AIR_WAYBILL,
                    }
                    else GraphEntityType.DOCUMENT
                ),
                source_document_id=record.document_id or record.segment_id,
                observation_ids=tuple(
                    sorted(
                        {
                            observation_id
                            for provenance in record.provenance
                            for observation_id in provenance.observation_ids
                        }
                    )
                ),
            )
            for record in records
            if record.document_id or record.segment_id
        ]
        if primary_record is None:
            return entities, []

        primary_id = primary_record.document_id or primary_record.segment_id
        if not primary_id:
            return entities, []
        invoice_records = [
            record
            for record in self._invoice_records_for_scope(
                records,
                primary_record,
                primary_invoice_scope,
            )
            if record.document_id or record.segment_id
        ]
        if not invoice_records:
            return entities, []

        invoice_ids_by_document = {
            record.document_id or record.segment_id: self._typed_graph_entity_id(
                "invoice",
                record.document_id or record.segment_id,
            )
            for record in invoice_records
        }
        transaction_id = self._typed_graph_entity_id(
            "transaction",
            *sorted(invoice_ids_by_document.values()),
        )
        transaction_observation_ids = tuple(
            sorted(
                {
                    observation_id
                    for record in invoice_records
                    for provenance in record.provenance
                    for observation_id in provenance.observation_ids
                }
            )
        )
        entities.append(
            GraphEntity(
                entity_id=transaction_id,
                entity_type=GraphEntityType.TRANSACTION,
                observation_ids=transaction_observation_ids,
            )
        )
        structural_links: list[EntityGraphLink] = []
        for record in invoice_records:
            document_id = record.document_id or record.segment_id
            invoice_id = invoice_ids_by_document[document_id]
            record_observation_ids = tuple(
                sorted(
                    {
                        observation_id
                        for provenance in record.provenance
                        for observation_id in provenance.observation_ids
                    }
                )
            )
            entities.append(
                GraphEntity(
                    entity_id=invoice_id,
                    entity_type=GraphEntityType.INVOICE,
                    source_document_id=document_id,
                    observation_ids=record_observation_ids,
                )
            )
            uses = tuple(
                item.value
                for item in self._evidence_uses_for_document(record)
                if item is not DocumentEvidenceUse.REVIEW_ONLY
            )
            structural_links.extend(
                (
                    self._approved_structural_graph_link(
                        document_id,
                        invoice_id,
                        link_type="source_document_represents_invoice",
                        scope="invoice",
                        usable_for=uses,
                    ),
                    self._approved_structural_graph_link(
                        invoice_id,
                        transaction_id,
                        link_type="invoice_belongs_to_transaction",
                        scope=DocumentLinkScope.SHIPMENT.value,
                        usable_for=uses,
                    ),
                )
            )

        invoice_document_ids = set(invoice_ids_by_document)
        for line in declaration_facts.goods.lines:
            source_document_id = self._goods_line_source_document_id(
                line,
                invoice_document_ids,
            )
            if source_document_id is None:
                continue
            line_entity_id = self._typed_graph_entity_id(
                "line",
                source_document_id,
                line.line_id,
            )
            entities.append(
                GraphEntity(
                    entity_id=line_entity_id,
                    entity_type=GraphEntityType.LINE,
                    source_document_id=source_document_id,
                    source_line_id=line.line_id,
                )
            )
            invoice_entity_id = invoice_ids_by_document[source_document_id]
            structural_links.append(
                self._approved_structural_graph_link(
                    line_entity_id,
                    invoice_entity_id,
                    link_type="invoice_contains_line",
                    scope=DocumentLinkScope.ITEM.value,
                    usable_for=(
                        DocumentEvidenceUse.CLASSIFICATION.value,
                        DocumentEvidenceUse.ORIGIN.value,
                        DocumentEvidenceUse.VALUATION.value,
                    ),
                )
            )
        return entities, structural_links

    def _build_charge_graph(
        self,
        records: Sequence[DocumentRecord],
        child_bundles: Sequence[DocumentBundle],
        graph_entities: Sequence[GraphEntity],
        document_links: Sequence[EntityGraphLink],
    ) -> tuple[
        list[GraphEntity],
        list[EntityGraphLink],
        list[ChargeAllocationResult],
    ]:
        """Build charge entities and fail-closed transaction allocations."""

        bundles_by_source_id: dict[str, DocumentBundle] = {}
        for bundle in child_bundles:
            for record in bundle.documents:
                for source_id in (record.document_id, record.segment_id):
                    if source_id:
                        bundles_by_source_id[source_id] = bundle
        links_by_source_id = {link.source_entity_id: link for link in document_links}
        transaction_ids = sorted(
            entity.entity_id for entity in graph_entities if entity.entity_type is GraphEntityType.TRANSACTION
        )
        charge_entities: list[GraphEntity] = []
        charge_links: list[EntityGraphLink] = []
        allocations: list[ChargeAllocationResult] = []
        seen_charge_ids: set[str] = set()
        for record in records:
            source_document_id = record.document_id or record.segment_id
            if not source_document_id:
                continue
            bundle = bundles_by_source_id.get(source_document_id)
            for evidence in self._charge_evidence_for_record(record, bundle):
                charge_id = self._typed_graph_entity_id(
                    "charge",
                    evidence.source_document_id,
                    evidence.field_key,
                    evidence.amount.canonical or evidence.amount.raw_token,
                    evidence.amount.currency or "",
                    *evidence.source_coordinates,
                )
                if charge_id in seen_charge_ids:
                    continue
                seen_charge_ids.add(charge_id)
                charge_link = self._charge_source_graph_link(
                    charge_id,
                    evidence,
                )
                charge_entities.append(
                    GraphEntity(
                        entity_id=charge_id,
                        entity_type=GraphEntityType.CHARGE,
                        source_document_id=evidence.source_document_id,
                        observation_ids=charge_link.observation_ids,
                    )
                )
                charge_links.append(charge_link)
                document_link = links_by_source_id.get(evidence.source_document_id)
                inclusion_reviewed = (
                    record.document_type is not DocumentType.INSURANCE_CERTIFICATE
                    or self._insurance_inclusion_reviewed(bundle, evidence)
                )
                transaction_targets = (
                    transaction_ids
                    if document_link is not None
                    and document_link.decision is LinkDecision.APPROVED
                    and document_link.scope == DocumentLinkScope.SHIPMENT.value
                    and DocumentEvidenceUse.VALUATION.value in document_link.usable_for
                    and len(transaction_ids) == 1
                    and inclusion_reviewed
                    else []
                )
                allocations.append(
                    allocate_charge(
                        charge_id,
                        evidence.amount,
                        transaction_targets,
                        field_key=evidence.field_key,
                        observation_ids=charge_link.observation_ids,
                    )
                )
        return charge_entities, charge_links, allocations

    def _insurance_inclusion_reviewed(
        self,
        bundle: DocumentBundle | None,
        evidence: _ReconciledChargeEvidence,
    ) -> bool:
        """Return whether a typed premium has an auditable inclusion decision."""

        if bundle is None:
            return False
        for insurance_document in bundle.valuation_evidence.insurance_documents:
            premium = insurance_document.premium_or_cost
            if (
                premium is None
                or premium.semantic_level is not InsuranceAmountSemanticLevel.PREMIUM_OR_COST
                or premium.inclusion_decision is InsuranceInclusionDecision.PENDING
                or not premium.reviewer_command_id
            ):
                continue
            amount = self._exact_charge_amount(premium.amount.value)
            if (
                amount is not None
                and amount.value == evidence.amount.value
                and amount.currency == evidence.amount.currency
            ):
                return True
        return False

    def _charge_evidence_for_record(
        self,
        record: DocumentRecord,
        bundle: DocumentBundle | None,
    ) -> tuple[_ReconciledChargeEvidence, ...]:
        """Return exact service/insurance charges attributable by stable ID."""

        if bundle is None or record.document_type not in {
            DocumentType.SERVICE_INVOICE,
            DocumentType.INSURANCE_CERTIFICATE,
        }:
            return ()
        source_document_id = record.document_id or record.segment_id
        if not source_document_id:
            return ()
        declaration_facts = [
            *bundle.declaration_facts.all_facts(),
            *bundle.declaration_facts.alternatives,
        ]
        if record.document_type is DocumentType.SERVICE_INVOICE:
            preferred_fields = (
                "valuation.service_charge",
                "valuation.service_amount",
                "valuation.service_gross_amount",
                "valuation.service_net_amount",
            )
            fallback_field = "valuation.service_amount"
        else:
            preferred_fields = ("valuation.insurance_amount",)
            fallback_field = "valuation.insurance_amount"

        for field_key in preferred_fields:
            evidence = self._charge_evidence_from_declaration_facts(
                record,
                declaration_facts,
                source_document_id=source_document_id,
                source_field_key=field_key,
                charge_field_key=field_key,
            )
            if evidence:
                return evidence

        if record.document_type is DocumentType.INSURANCE_CERTIFICATE:
            evidence = self._charge_evidence_from_evidence_facts(
                record,
                bundle.valuation_evidence.insurance_amounts,
                source_document_id=source_document_id,
                charge_field_key=fallback_field,
            )
            if evidence:
                return evidence

        return self._charge_evidence_from_declaration_facts(
            record,
            declaration_facts,
            source_document_id=source_document_id,
            source_field_key="invoice.total_amount",
            charge_field_key=fallback_field,
        )

    def _charge_evidence_from_declaration_facts(
        self,
        record: DocumentRecord,
        facts: Sequence[DeclarationFact],
        *,
        source_document_id: str,
        source_field_key: str,
        charge_field_key: str,
    ) -> tuple[_ReconciledChargeEvidence, ...]:
        """Parse exact source-attributable declaration charge facts."""

        evidence: list[_ReconciledChargeEvidence] = []
        seen: set[tuple[str, str | None, tuple[str, ...]]] = set()
        for fact in facts:
            if fact.key.casefold() != source_field_key:
                continue
            if not self._declaration_fact_is_from_record(fact, record):
                continue
            amount = self._exact_charge_amount(fact.value)
            if amount is None:
                continue
            source_coordinates = tuple(sorted(self._anchor_coordinate(anchor) for anchor in fact.anchors))
            key = (
                amount.canonical or amount.raw_token,
                amount.currency,
                source_coordinates,
            )
            if key in seen:
                continue
            seen.add(key)
            evidence.append(
                _ReconciledChargeEvidence(
                    source_document_id=source_document_id,
                    field_key=charge_field_key,
                    amount=amount,
                    source_coordinates=source_coordinates,
                )
            )
        return tuple(evidence)

    def _charge_evidence_from_evidence_facts(
        self,
        record: DocumentRecord,
        facts: Sequence[EvidenceFact],
        *,
        source_document_id: str,
        charge_field_key: str,
    ) -> tuple[_ReconciledChargeEvidence, ...]:
        """Parse exact source-attributable legacy valuation facts."""

        evidence: list[_ReconciledChargeEvidence] = []
        seen: set[tuple[str, str | None, tuple[str, ...]]] = set()
        for fact in facts:
            if not self._evidence_fact_is_from_record(fact, record):
                continue
            amount = self._exact_charge_amount(fact.value)
            if amount is None:
                continue
            source_coordinates = tuple(
                sorted(self._provenance_coordinate(provenance) for provenance in fact.provenance)
            )
            key = (
                amount.canonical or amount.raw_token,
                amount.currency,
                source_coordinates,
            )
            if key in seen:
                continue
            seen.add(key)
            evidence.append(
                _ReconciledChargeEvidence(
                    source_document_id=source_document_id,
                    field_key=charge_field_key,
                    amount=amount,
                    source_coordinates=source_coordinates,
                )
            )
        return tuple(evidence)

    @staticmethod
    def _declaration_fact_is_from_record(
        fact: DeclarationFact,
        record: DocumentRecord,
    ) -> bool:
        """Require every supplied stable anchor ID to identify this record."""

        allowed_ids = {source_id for source_id in (record.document_id, record.segment_id) if source_id}
        supplied_ids = {
            source_id
            for anchor in fact.anchors
            for source_id in (
                anchor.source_document_id,
                anchor.source_segment_id,
            )
            if source_id
        }
        return bool(supplied_ids) and supplied_ids <= allowed_ids

    @staticmethod
    def _evidence_fact_is_from_record(
        fact: EvidenceFact,
        record: DocumentRecord,
    ) -> bool:
        """Require every supplied stable provenance ID to identify this record."""

        allowed_ids = {source_id for source_id in (record.document_id, record.segment_id) if source_id}
        supplied_ids = {
            source_id
            for provenance in fact.provenance
            for source_id in (
                provenance.source_document_id,
                provenance.source_segment_id,
            )
            if source_id
        }
        return bool(supplied_ids) and supplied_ids <= allowed_ids

    @staticmethod
    def _exact_charge_amount(value: object) -> ExactCustomsNumber | None:
        """Parse one exact currency amount without binary-float conversion."""

        if isinstance(value, ExactCustomsNumber):
            amount = value
        else:
            currency_hint = ""
            raw_value: object = value
            if isinstance(value, dict):
                raw_value = next(
                    (
                        value[key]
                        for key in ("amount", "value", "canonical", "raw_token")
                        if value.get(key) not in (None, "")
                    ),
                    "",
                )
                currency_hint = str(value.get("currency") or "")
            raw_text = str(raw_value or "").strip()
            currency_matches = re.findall(r"(?<![A-Z])[A-Z]{3}(?![A-Z])", raw_text.upper())
            currency = normalize_iso_currency_code(currency_hint)
            if currency is None:
                currency = next(
                    (
                        normalized
                        for token in reversed(currency_matches)
                        if (normalized := normalize_iso_currency_code(token)) is not None
                    ),
                    None,
                )
            numeric_matches = re.findall(
                r"[-+]?\d(?:[\d\s.,]*\d)?",
                raw_text,
            )
            if not numeric_matches or currency is None:
                return None
            raw_number = numeric_matches[-1].strip()
            compact_number = raw_number.replace("\u00a0", "").replace(" ", "").replace("'", "")
            ambiguous_single_separator = bool(
                re.fullmatch(r"[-+]?\d+[,.]\d{3}", compact_number)
                and compact_number.count(",") + compact_number.count(".") == 1
            )
            if ambiguous_single_separator:
                amount = ExactCustomsNumber(
                    raw_token=raw_number,
                    canonical=None,
                    value=None,
                    currency=currency,
                    locale=None,
                    ambiguous=True,
                    requires_review=True,
                )
            else:
                locale = "en-US"
                if "," in raw_number and ("." not in raw_number or raw_number.rfind(",") > raw_number.rfind(".")):
                    locale = "de-DE"
                try:
                    amount = ExactCustomsNumber.parse(
                        raw_number,
                        locale=locale,
                        currency=currency,
                    )
                except (ArithmeticError, ValueError):
                    return None
        if (
            amount.value is None
            and amount.ambiguous
            and amount.requires_review
            and normalize_iso_currency_code(amount.currency) is not None
        ):
            return amount
        if (
            amount.value is None
            or amount.ambiguous
            or amount.requires_review
            or amount.currency_mismatch
            or normalize_iso_currency_code(amount.currency) is None
        ):
            return None
        return amount

    @staticmethod
    def _anchor_coordinate(anchor: DeclarationSourceAnchor) -> str:
        """Return a filename-free stable source coordinate."""

        return "|".join(
            (
                anchor.source_document_id,
                anchor.source_segment_id,
                str(anchor.page_number or ""),
                str(anchor.table_id or ""),
                str(anchor.row_number or ""),
                str(anchor.line_number or ""),
            )
        )

    @staticmethod
    def _provenance_coordinate(provenance: EvidenceProvenance) -> str:
        """Return a filename-free stable source coordinate."""

        return "|".join(
            (
                provenance.source_document_id,
                provenance.source_segment_id,
                str(provenance.page_number or ""),
                str(provenance.table_id or ""),
                str(provenance.row_number or ""),
                str(provenance.line_number or ""),
            )
        )

    @staticmethod
    def _charge_source_graph_link(
        charge_entity_id: str,
        evidence: _ReconciledChargeEvidence,
    ) -> EntityGraphLink:
        """Bind one exact charge to its immutable source document."""

        payload = json.dumps(
            {
                "amount": evidence.amount.canonical,
                "currency": evidence.amount.currency,
                "field_key": evidence.field_key,
                "source_coordinates": evidence.source_coordinates,
                "source_document_id": evidence.source_document_id,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(payload.encode()).hexdigest()
        observation = EntityLinkObservation(
            observation_id=f"charge-observation:{digest[:24]}",
            source_entity_id=charge_entity_id,
            target_entity_id=evidence.source_document_id,
            rule_id="deterministic_charge_extraction.v1",
            evidence_payload_json=payload,
            evidence_sha256=digest,
        )
        return EntityGraphLink(
            link_id=f"charge-source-link:{digest[:24]}",
            source_entity_id=charge_entity_id,
            target_entity_id=evidence.source_document_id,
            link_type="document_reports_valuation_charge",
            scope="document",
            observation_ids=(observation.observation_id,),
            observations=(observation,),
            confidence=Decimal("0.9"),
            decision=LinkDecision.APPROVED,
            usable_for=(
                DocumentEvidenceUse.VALUATION.value,
                DocumentEvidenceUse.REVIEW_ONLY.value,
            ),
        )

    @staticmethod
    def _typed_graph_entity_id(prefix: str, *stable_parts: str) -> str:
        """Return a filename-independent graph entity identifier."""

        digest = hashlib.sha256("|".join(stable_parts).encode()).hexdigest()[:24]
        return f"{prefix}:{digest}"

    @staticmethod
    def _goods_line_source_document_id(
        line: DeclarationGoodsLine,
        allowed_document_ids: set[str],
    ) -> str | None:
        """Return the immutable invoice source ID for one declaration row."""

        candidates = {
            anchor.source_document_id or anchor.source_segment_id
            for fact in line.facts()
            for anchor in fact.anchors
            if (anchor.source_document_id or anchor.source_segment_id) in allowed_document_ids
        }
        if len(candidates) == 1:
            return next(iter(candidates))
        return None

    @staticmethod
    def _approved_structural_graph_link(
        source_entity_id: str,
        target_entity_id: str,
        *,
        link_type: str,
        scope: str,
        usable_for: tuple[str, ...],
    ) -> EntityGraphLink:
        """Return one content-addressed deterministic structural relationship."""

        payload = json.dumps(
            {
                "link_type": link_type,
                "scope": scope,
                "source_entity_id": source_entity_id,
                "target_entity_id": target_entity_id,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(payload.encode()).hexdigest()
        observation = EntityLinkObservation(
            observation_id=f"link-observation:{digest[:24]}",
            source_entity_id=source_entity_id,
            target_entity_id=target_entity_id,
            rule_id="deterministic_transaction_scaffold.v1",
            evidence_payload_json=payload,
            evidence_sha256=digest,
        )
        return EntityGraphLink(
            link_id=f"structural-link:{digest[:24]}",
            source_entity_id=source_entity_id,
            target_entity_id=target_entity_id,
            link_type=link_type,
            scope=scope,
            observation_ids=(observation.observation_id,),
            observations=(observation,),
            confidence=Decimal("1"),
            decision=LinkDecision.APPROVED,
            usable_for=usable_for,
        )

    def _build_entity_conflicts(
        self,
        conflicts: Sequence[EvidenceConflict],
        declaration_facts: DeclarationFactBundle,
        records: Sequence[DocumentRecord],
        graph_entities: Sequence[GraphEntity],
    ) -> tuple[EntityConflict, ...]:
        """Project attributable unresolved conflicts into the immutable graph."""

        known_entity_ids = {entity.entity_id for entity in graph_entities}
        affected_logistics_entity_ids = tuple(
            sorted(
                entity.entity_id
                for entity in graph_entities
                if entity.entity_type
                in {GraphEntityType.TRANSACTION, GraphEntityType.LINE}
            )
        )
        records_by_filename: dict[str, list[DocumentRecord]] = {}
        records_by_stable_id: dict[str, list[DocumentRecord]] = {}
        for record in records:
            records_by_filename.setdefault(record.filename, []).append(record)
            for stable_id in {record.document_id, record.segment_id} - {""}:
                records_by_stable_id.setdefault(stable_id, []).append(record)

        def entity_id_for_provenance(
            provenance: EvidenceProvenance,
        ) -> str | None:
            stable_ids = {
                stable_id
                for stable_id in (
                    provenance.source_document_id,
                    provenance.source_segment_id,
                )
                if stable_id
            }
            if stable_ids:
                resolved_records: list[DocumentRecord] = []
                for stable_id in stable_ids:
                    matches = records_by_stable_id.get(stable_id, [])
                    if len(matches) != 1:
                        return None
                    resolved_records.append(matches[0])
                if any(record is not resolved_records[0] for record in resolved_records[1:]):
                    return None
                entity_id = resolved_records[0].document_id or resolved_records[0].segment_id
                return entity_id if entity_id in known_entity_ids else None
            matches = [
                record
                for record in records_by_filename.get(
                    provenance.source_document,
                    [],
                )
                if not (record.document_id or record.segment_id)
            ]
            if len(records_by_filename.get(provenance.source_document, [])) != 1:
                return None
            if len(matches) != 1:
                return None
            entity_id = matches[0].document_id or matches[0].segment_id
            return entity_id if entity_id in known_entity_ids else None

        comparable_facts = [
            *declaration_facts.all_facts(),
            *declaration_facts.alternatives,
        ]
        projected: dict[str, EntityConflict] = {}
        for conflict in conflicts:
            normalized_values = {normalize_conflict_value(conflict.field_key, value).key for value in conflict.values}
            candidates_by_key: dict[
                tuple[str, str],
                EntityConflictCandidate,
            ] = {}
            for fact in comparable_facts:
                if fact.key != conflict.field_key:
                    continue
                normalized_fact = normalize_conflict_value(
                    conflict.field_key,
                    fact.value,
                )
                if normalized_fact.key not in normalized_values:
                    continue
                for anchor in fact.anchors:
                    provenance = anchor.to_provenance()
                    entity_id = entity_id_for_provenance(provenance)
                    if entity_id is None:
                        continue
                    display_value = str(fact.value)
                    observation_payload = "|".join(
                        (
                            entity_id,
                            conflict.field_key,
                            normalized_fact.kind,
                            normalized_fact.key,
                            provenance.source_segment_id,
                            str(provenance.page_number or ""),
                            str(provenance.table_id or ""),
                            str(provenance.row_number or ""),
                        )
                    )
                    observation_id = (
                        "conflict-observation:" + hashlib.sha256(observation_payload.encode()).hexdigest()[:24]
                    )
                    candidate_key = (entity_id, display_value)
                    existing = candidates_by_key.get(candidate_key)
                    observation_ids = {
                        observation_id,
                        *(existing.observation_ids if existing is not None else ()),
                    }
                    candidates_by_key[candidate_key] = EntityConflictCandidate(
                        value=display_value,
                        entity_id=entity_id,
                        observation_ids=tuple(sorted(observation_ids)),
                    )
            candidates = tuple(
                sorted(
                    candidates_by_key.values(),
                    key=lambda item: (item.entity_id, item.value),
                )
            )
            if len(candidates) < 2 or len({item.value for item in candidates}) < 2:
                continue
            observation_ids = tuple(
                sorted({observation_id for candidate in candidates for observation_id in candidate.observation_ids})
            )
            identity_payload = json.dumps(
                {
                    "candidates": [[candidate.entity_id, candidate.value] for candidate in candidates],
                    "field_key": conflict.field_key,
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            conflict_id = "entity-conflict:" + hashlib.sha256(identity_payload.encode()).hexdigest()[:24]
            projected[conflict_id] = EntityConflict(
                conflict_id=conflict_id,
                field_key=conflict.field_key,
                entity_ids=tuple(item.entity_id for item in candidates),
                values=tuple(item.value for item in candidates),
                observation_ids=observation_ids,
                candidates=candidates,
                affected_entity_ids=(
                    affected_logistics_entity_ids
                    if conflict.field_key.startswith(("package.", "transport."))
                    else ()
                ),
                suggested_reviewer_action=(
                    "Compare every cited source and explicitly select or correct "
                    f"the authoritative {conflict.field_key} value."
                ),
            )
        return tuple(projected[key] for key in sorted(projected))

    def _build_document_links(
        self,
        records: list[DocumentRecord],
        primary_record: DocumentRecord | None,
        child_bundles: list[DocumentBundle] | None = None,
        *,
        graph_entities: Sequence[GraphEntity] = (),
        declaration_facts: DeclarationFactBundle | None = None,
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
        graph_line_rows = self._graph_line_rows(
            graph_entities,
            declaration_facts,
        )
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
                    graph_line_rows=graph_line_rows,
                )
            )
        return links

    @staticmethod
    def _graph_line_rows(
        graph_entities: Sequence[GraphEntity],
        declaration_facts: DeclarationFactBundle | None,
    ) -> tuple[tuple[GraphEntity, DeclarationGoodsLine], ...]:
        """Pair graph line entities with their source declaration rows."""

        if declaration_facts is None:
            return ()
        lines_by_source: dict[tuple[str, str], DeclarationGoodsLine] = {}
        for line in declaration_facts.goods.lines:
            source_ids = {
                anchor.source_document_id or anchor.source_segment_id
                for fact in line.facts()
                for anchor in fact.anchors
                if anchor.source_document_id or anchor.source_segment_id
            }
            for source_id in source_ids:
                lines_by_source[(source_id, line.line_id)] = line
        return tuple(
            (entity, lines_by_source[(entity.source_document_id, entity.source_line_id)])
            for entity in graph_entities
            if entity.entity_type is GraphEntityType.LINE
            and entity.source_document_id is not None
            and entity.source_line_id is not None
            and (entity.source_document_id, entity.source_line_id) in lines_by_source
        )

    def _assess_document_link(
        self,
        primary_record: DocumentRecord,
        support_record: DocumentRecord,
        *,
        primary_bundle: DocumentBundle | None,
        support_bundle: DocumentBundle | None,
        graph_line_rows: Sequence[tuple[GraphEntity, DeclarationGoodsLine]] = (),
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
        quantity_conflict = bool(primary_quantities and support_quantities and not shared_quantities)
        package_count_conflict = self._package_count_conflict(primary_bundle, support_bundle)
        transport_conflict = self._transport_identity_conflict(
            primary_bundle,
            support_bundle,
            support_record=support_record,
        )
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
            int(bool(party_overlap))
            + int(bool(date_overlap))
            + int(bool(shared_goods))
            + int(bool(shared_quantities) and not quantity_conflict)
        )
        if transport_conflict or quantity_conflict or package_count_conflict:
            medium_score = max(0, medium_score - 1)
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
        if shared_quantities and not quantity_conflict:
            reasons.append(f"matching quantity/weight: {', '.join(shared_quantities[:3])}")
        if quantity_conflict:
            reasons.append("conflicting quantity or mass")
        if package_count_conflict:
            reasons.append("conflicting package count")
        if transport_conflict:
            reasons.append("conflicting transport mode, route, or vehicle")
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

        exact_covered_line_ids = self._exact_covered_line_entity_ids(
            support_record,
            support_bundle,
            graph_line_rows,
            shared_item_ids=shared_ids,
        )
        if exact_covered_line_ids:
            reasons.append("exact unique invoice-row coverage")
            evidence.extend(
                self._link_evidence(
                    support_record,
                    "document_link.covered_invoice_rows",
                )
            )
        normalized_item_reference_tokens = {
            token
            for item_identifier in shared_ids
            if (token := self._normalise_reference_token(item_identifier)) is not None
        }
        shipment_references = [
            reference for reference in shared_refs if reference not in normalized_item_reference_tokens
        ]
        has_shipment_reference = bool(shipment_references)
        has_item_reference = bool(shared_ids)
        has_exact_reference = has_shipment_reference or has_item_reference
        has_medium_link = medium_score >= 2 and not product_mismatch
        has_current_origin_proof = self._has_current_origin_proof(
            support_record,
            support_bundle,
        )
        shipment_document = support_record.document_type in {
            DocumentType.PACKING_LIST,
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.BILL_OF_LADING,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
        }
        certificate_document = support_record.document_type in {
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
        }
        technical_document = support_record.document_type in {
            DocumentType.CERTIFICATE_OF_ANALYSIS,
            DocumentType.CERTIFICATE_OF_QUALITY,
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.TECHNICAL_SHEET,
            DocumentType.BILL_OF_MATERIALS,
        }
        valuation_charge_document = support_record.document_type in {
            DocumentType.FREIGHT_INVOICE,
            DocumentType.SERVICE_INVOICE,
            DocumentType.INSURANCE_CERTIFICATE,
        }
        line_entity_ids = tuple(sorted(entity.entity_id for entity, _line in graph_line_rows))
        if shipment_document and has_shipment_reference and not product_mismatch:
            approved_coverage = line_entity_ids
        elif shipment_document and has_item_reference and exact_covered_line_ids and not product_mismatch:
            approved_coverage = exact_covered_line_ids
        elif certificate_document and has_shipment_reference and not product_mismatch:
            certificate_rows = (
                support_bundle.declaration_facts.certificate_goods_rows if support_bundle is not None else []
            )
            approved_coverage = exact_covered_line_ids if certificate_rows else line_entity_ids
        else:
            approved_coverage = exact_covered_line_ids
        row_scoped_approval = bool(approved_coverage) and (certificate_document or technical_document)
        exact_document_approval = (
            (shipment_document and (has_shipment_reference or (has_item_reference and bool(approved_coverage))))
            or (
                not certificate_document
                and not technical_document
                and (has_shipment_reference if valuation_charge_document else has_exact_reference)
            )
            or same_invoice_representation
            or credit_debit_relation
        )
        packing_like = support_record.document_type in {
            DocumentType.PACKING_LIST,
            DocumentType.DELIVERY_NOTE,
            DocumentType.WEIGHT_CERTIFICATE,
        }
        shipment_conflict = shipment_document and (
            transport_conflict
            or ((quantity_conflict or package_count_conflict) and not packing_like)
        )
        approved = (
            (row_scoped_approval or exact_document_approval)
            and not product_mismatch
            and not (shipment_conflict and not has_shipment_reference)
        )
        has_ambiguous_signal = bool(
            has_exact_reference
            or exact_covered_line_ids
            or same_parent_bundle
            or has_medium_link
            or medium_score >= 1
            or has_current_origin_proof
        )
        if approved:
            applicability = DocumentLinkApplicability.LINKED
            if same_invoice_representation:
                relation = "represents_same_invoice_transaction"
            elif credit_debit_relation:
                relation = "adjusts_invoice_value"
            elif support_record.document_type == DocumentType.CERTIFICATE_OF_ORIGIN:
                relation = "supports_non_preferential_origin_evidence"
            elif support_record.document_type == DocumentType.ATR_MOVEMENT_CERTIFICATE:
                relation = "supports_movement_evidence"
            elif certificate_document:
                relation = "supports_origin_evidence"
            elif technical_document:
                relation = "supports_covered_invoice_rows"
            else:
                relation = "supports_primary_goods_document"
            confidence = min(
                0.95,
                max(
                    0.75,
                    min(primary_record.confidence, support_record.confidence) + (0.1 if has_exact_reference else 0.0),
                ),
            )
            scope = (
                DocumentLinkScope.ITEM
                if (
                    (row_scoped_approval and not shipment_document)
                    or (shipment_document and has_item_reference and not has_shipment_reference)
                )
                else DocumentLinkScope.SHIPMENT
            )
            usable_for = self._field_aware_link_evidence_uses(
                support_record,
                support_bundle,
            )
            exclusion_reasons: list[str] = []
        elif has_ambiguous_signal:
            applicability = DocumentLinkApplicability.NEEDS_REVIEW
            relation = "possible_supporting_document"
            confidence = 0.55 if has_exact_reference else 0.45
            scope = DocumentLinkScope.ITEM if exact_covered_line_ids or shared_ids else DocumentLinkScope.UNKNOWN
            usable_for = [DocumentEvidenceUse.REVIEW_ONLY]
            exclusion_reasons = [
                "supporting document requires reviewer confirmation before it can affect customs decisions"
            ]
            if has_current_origin_proof and not (has_exact_reference or exact_covered_line_ids):
                exclusion_reasons.append("origin evidence alone does not prove transaction or row coverage")
            if same_parent_bundle and not has_exact_reference:
                exclusion_reasons.append("same upload is not authoritative transaction evidence")
            if product_mismatch:
                exclusion_reasons.append("goods description differs from the primary commercial invoice")
            if shipment_conflict:
                exclusion_reasons.append(
                    "transport mode, route, or package mass conflicts with the current shipment"
                )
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
            has_strong_link=has_exact_reference,
            shared_goods=bool(shared_goods),
            shared_quantities=bool(shared_quantities) and not quantity_conflict,
            transport_conflict=(
                transport_conflict
                if packing_like
                or DocumentEvidenceUse.TRANSPORT in self._evidence_uses_for_document(support_record)
                else transport_conflict or quantity_conflict or package_count_conflict
            ),
            product_mismatch=product_mismatch,
            goods_unrelated=bool(primary_goods) and not shared_goods,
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
                "covered_entity_ids": sorted(approved_coverage),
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
            covered_entity_ids=tuple(sorted(approved_coverage)),
            usable_for=tuple(item.value for item in usable_for),
            shipment_linkage=shipment_linkage.value,
            exclusion_reasons=tuple(exclusion_reasons),
        )

    def _exact_covered_line_entity_ids(
        self,
        support_record: DocumentRecord,
        support_bundle: DocumentBundle | None,
        graph_line_rows: Sequence[tuple[GraphEntity, DeclarationGoodsLine]],
        *,
        shared_item_ids: Sequence[str],
    ) -> tuple[str, ...]:
        """Return uniquely and exactly covered primary-invoice row entities."""

        if support_bundle is None or not graph_line_rows:
            return ()
        covered: set[str] = set()
        for item_identifier in shared_item_ids:
            matches = [
                entity.entity_id
                for entity, line in graph_line_rows
                if self._normalized_identifier(item_identifier)
                in self._normalized_identifier(self._graph_line_evidence_text(line))
            ]
            if len(matches) == 1:
                covered.add(matches[0])

        if support_record.document_type in {
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
            DocumentType.ATR_MOVEMENT_CERTIFICATE,
        }:
            for row in support_bundle.declaration_facts.certificate_goods_rows:
                matches = [
                    entity.entity_id
                    for entity, line in graph_line_rows
                    if self._certificate_row_exactly_matches_line(row, line)
                ]
                if len(matches) == 1:
                    covered.add(matches[0])

        if support_record.document_type in {
            DocumentType.CERTIFICATE_OF_ANALYSIS,
            DocumentType.CERTIFICATE_OF_QUALITY,
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.TECHNICAL_SHEET,
            DocumentType.BILL_OF_MATERIALS,
        }:
            for row in support_bundle.declaration_facts.technical_analysis_rows:
                matches = [
                    entity.entity_id
                    for entity, line in graph_line_rows
                    if self._technical_row_exactly_matches_line(row, line)
                ]
                if len(matches) == 1:
                    covered.add(matches[0])
            for candidate in support_bundle.goods_candidates:
                matches = [
                    entity.entity_id
                    for entity, line in graph_line_rows
                    if self._certificate_row_exactly_matches_line(candidate, line)
                ]
                if len(matches) == 1:
                    covered.add(matches[0])
        return tuple(sorted(covered))

    @classmethod
    def _certificate_row_exactly_matches_line(
        cls,
        row: object,
        line: DeclarationGoodsLine,
    ) -> bool:
        """Return whether one structured certificate row uniquely fits a line."""

        description = cls._normalized_goods_description(str(getattr(row, "description", "") or ""))
        line_description = cls._normalized_goods_description(
            str(line.description.value if line.description is not None else "")
        )
        if not description or description != line_description:
            return False
        row_quantity = getattr(row, "quantity", None)
        if row_quantity is not None:
            if line.quantity is None:
                return False
            if cls._normalized_decimal_value(row_quantity) != cls._normalized_decimal_value(line.quantity.value):
                return False
        row_unit = cls._normalized_unit_value(getattr(row, "unit", None))
        if row_unit:
            line_unit = cls._normalized_unit_value(line.unit.value if line.unit is not None else None)
            if line_unit != row_unit:
                return False
        return True

    @classmethod
    def _technical_row_exactly_matches_line(
        cls,
        row: object,
        line: DeclarationGoodsLine,
    ) -> bool:
        """Return whether technical evidence has exact product/lot row scope."""

        description = cls._normalized_goods_description(str(getattr(row, "product_description", "") or ""))
        line_description = cls._normalized_goods_description(
            str(line.description.value if line.description is not None else "")
        )
        if description and description == line_description:
            return True
        lot = cls._normalized_identifier(str(getattr(row, "lot_batch_number", "") or ""))
        return bool(lot and lot in cls._normalized_identifier(cls._graph_line_evidence_text(line)))

    @staticmethod
    def _graph_line_evidence_text(line: DeclarationGoodsLine) -> str:
        """Return source-row text used only for exact identifier matching."""

        values: list[str] = []
        for fact in line.facts():
            values.append(str(fact.value or ""))
            values.extend(anchor.excerpt for anchor in fact.anchors if anchor.excerpt)
        return " ".join(values)

    @staticmethod
    def _normalized_goods_description(value: str) -> str:
        """Normalize a goods description without fuzzy or semantic matching."""

        normalized = re.sub(r"[^0-9A-Za-zА-Яа-я]+", " ", value.casefold())
        return re.sub(r"\s+", " ", normalized).strip()

    @staticmethod
    def _normalized_identifier(value: str) -> str:
        """Normalize an exact item identifier for containment checks."""

        return re.sub(r"[^0-9A-Z]", "", value.upper())

    @staticmethod
    def _normalized_decimal_value(value: object) -> str:
        """Normalize an exact numeric comparison without binary-float math."""

        normalized = normalize_conflict_value("goods.quantity", str(value))
        return f"{normalized.kind}:{normalized.key}"

    @staticmethod
    def _normalized_unit_value(value: object | None) -> str:
        """Normalize an exact unit label."""

        return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())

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
        record_id = record.document_id or record.segment_id
        return any(
            (
                bool(record_id)
                and record_id
                in {
                    provenance.source_document_id,
                    provenance.source_segment_id,
                }
            )
            or (
                not record_id
                and not (provenance.source_document_id or provenance.source_segment_id)
                and provenance.source_document == record.filename
            )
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
        transport_conflict: bool = False,
        product_mismatch: bool = False,
        goods_unrelated: bool = False,
    ) -> DocumentShipmentLinkage:
        """Classify a support document's shipment relationship."""

        packing_like = record.document_type in {
            DocumentType.PACKING_LIST,
            DocumentType.DELIVERY_NOTE,
            DocumentType.WEIGHT_CERTIFICATE,
        }
        if packing_like:
            if product_mismatch and applicability != DocumentLinkApplicability.LINKED:
                return DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
            if transport_conflict and applicability != DocumentLinkApplicability.LINKED:
                if shared_goods and not has_strong_link:
                    return DocumentShipmentLinkage.UPSTREAM_SUPPLIER_CHAIN
                return DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
            return DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT
        transport_typed = DocumentEvidenceUse.TRANSPORT in self._evidence_uses_for_document(record)
        if applicability == DocumentLinkApplicability.UNLINKED:
            # Uploaded together is not enough. An unlinked B/L may still describe
            # the current consignment when the invoice has no goods to contradict
            # (complementary packing + B/L). It must not win packet masses when
            # the invoice already names different goods.
            if not transport_typed:
                return DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
            if product_mismatch or goods_unrelated:
                return DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
            if transport_conflict:
                if shared_goods and not has_strong_link:
                    return DocumentShipmentLinkage.UPSTREAM_SUPPLIER_CHAIN
                return DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
            return DocumentShipmentLinkage.CURRENT_TRANSPORT_OR_MOVEMENT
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
            if transport_conflict and applicability != DocumentLinkApplicability.LINKED:
                return DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
            return DocumentShipmentLinkage.CURRENT_TRANSPORT_OR_MOVEMENT
        if applicability == DocumentLinkApplicability.LINKED and record.document_type in {
            DocumentType.CERTIFICATE_OF_ORIGIN,
            DocumentType.PROOF_OF_ORIGIN,
            DocumentType.SUPPLIER_DECLARATION,
        }:
            return DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT
        if transport_typed:
            if transport_conflict:
                if shared_goods and not has_strong_link:
                    return DocumentShipmentLinkage.UPSTREAM_SUPPLIER_CHAIN
                if applicability != DocumentLinkApplicability.LINKED:
                    return DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
            return DocumentShipmentLinkage.CURRENT_TRANSPORT_OR_MOVEMENT
        if shared_goods and not has_strong_link and not shared_quantities:
            return DocumentShipmentLinkage.UPSTREAM_SUPPLIER_CHAIN
        if applicability == DocumentLinkApplicability.NEEDS_REVIEW:
            return DocumentShipmentLinkage.UNLINKED_REVIEW_ONLY
        return DocumentShipmentLinkage.PRIMARY_CURRENT_SHIPMENT

    def _transport_identity_conflict(
        self,
        primary_bundle: DocumentBundle | None,
        support_bundle: DocumentBundle | None,
        *,
        support_record: DocumentRecord,
    ) -> bool:
        """Return whether support transport identity conflicts with the primary invoice."""

        primary_family = self._transport_mode_family(primary_bundle)
        support_family = self._transport_mode_family(
            support_bundle,
            document_type=support_record.document_type,
        )
        if primary_family and support_family and primary_family != support_family:
            return True
        primary_from = self._transport_fact_text(primary_bundle, "route_from")
        support_from = self._transport_fact_text(support_bundle, "route_from")
        primary_to = self._transport_fact_text(primary_bundle, "route_to")
        support_to = self._transport_fact_text(support_bundle, "route_to")
        if primary_to and support_to and not self._location_tokens_overlap(primary_to, support_to):
            return True
        if primary_from and support_from and not self._location_tokens_overlap(primary_from, support_from):
            return True
        primary_vehicle = self._transport_fact_text(primary_bundle, "vessel_or_vehicle")
        support_vehicle = self._transport_fact_text(support_bundle, "vessel_or_vehicle")
        if (
            primary_family
            and support_family
            and primary_family != support_family
            and primary_vehicle
            and support_vehicle
            and not self._location_tokens_overlap(primary_vehicle, support_vehicle)
        ):
            return True
        return False

    def _transport_mode_family(
        self,
        bundle: DocumentBundle | None,
        *,
        document_type: DocumentType | None = None,
    ) -> str | None:
        """Return sea/road/air/rail family from facts, type, or route wording."""

        if document_type in {
            DocumentType.BILL_OF_LADING,
            DocumentType.SEA_WAYBILL,
        }:
            return "sea"
        if document_type in {DocumentType.CMR, DocumentType.RAIL_WAYBILL}:
            return "road" if document_type is DocumentType.CMR else "rail"
        if document_type is DocumentType.AIR_WAYBILL:
            return "air"
        texts: list[str] = []
        if bundle is not None:
            for field_name in ("mode", "vessel_or_vehicle", "route_from", "route_to"):
                value = self._transport_fact_text(bundle, field_name)
                if value:
                    texts.append(value)
            for fact in bundle.declaration_facts.incoterms.facts():
                texts.append(str(fact.value or ""))
        blob = " ".join(texts).casefold()
        if any(
            token in blob
            for token in (
                "port of loading",
                "port of discharge",
                "vessel",
                "ocean",
                "sea",
                "bill of lading",
            )
        ):
            return "sea"
        if any(token in blob for token in ("air waybill", "airport", "flight")):
            return "air"
        if any(token in blob for token in ("rail", "wagon")):
            return "rail"
        if any(token in blob for token in ("cmr", "truck", "road", "lkw", "dap", "ddp", "exw")):
            return "road"
        mode = self._transport_fact_text(bundle, "mode")
        if not mode:
            return None
        lowered = mode.casefold()
        if any(token in lowered for token in ("sea", "ocean", "vessel")):
            return "sea"
        if any(token in lowered for token in ("air",)):
            return "air"
        if any(token in lowered for token in ("rail",)):
            return "rail"
        if any(token in lowered for token in ("road", "truck", "lkw")):
            return "road"
        return None

    @staticmethod
    def _transport_fact_text(bundle: DocumentBundle | None, field_name: str) -> str:
        """Return a transport declaration fact as plain text."""

        if bundle is None:
            return ""
        fact = getattr(bundle.declaration_facts.transport, field_name, None)
        if fact is None or fact.value in (None, ""):
            return ""
        return str(fact.value)

    @staticmethod
    def _location_tokens_overlap(left: str, right: str) -> bool:
        """Return whether two location/identity strings share a significant token."""

        def tokens(value: str) -> set[str]:
            return {
                token
                for token in re.findall(r"[a-z0-9]{3,}", value.casefold())
                if token not in {"the", "and", "port", "from", "via"}
            }

        left_tokens = tokens(left)
        right_tokens = tokens(right)
        return bool(left_tokens and right_tokens and left_tokens & right_tokens)

    def _package_count_conflict(
        self,
        primary_bundle: DocumentBundle | None,
        support_bundle: DocumentBundle | None,
    ) -> bool:
        """Return whether package counts exist on both sides and disagree."""

        primary_count = self._package_count_value(primary_bundle)
        support_count = self._package_count_value(support_bundle)
        if primary_count is None or support_count is None:
            return False
        return primary_count != support_count

    def _package_count_value(self, bundle: DocumentBundle | None) -> int | None:
        """Return a parsed package count from declaration facts when present."""

        if bundle is None or bundle.declaration_facts.packages.package_count is None:
            return None
        raw = str(bundle.declaration_facts.packages.package_count.value or "")
        match = re.search(r"\d+", raw.replace(" ", "").replace(",", "").replace(".", ""))
        if match is None:
            return None
        try:
            return int(match.group(0))
        except ValueError:
            return None

    def _scrub_non_current_shipment_declaration_facts(
        self,
        declaration_facts: DeclarationFactBundle,
        records: Sequence[DocumentRecord],
        primary_record: DocumentRecord | None,
        entity_links: Sequence[EntityGraphLink],
    ) -> None:
        """Demote selected packet logistics/value facts from unlinked sources."""

        if primary_record is None:
            return
        authorized = self._current_shipment_source_keys(
            records,
            primary_record,
            entity_links,
        )
        if not authorized:
            return
        gated_groups = (
            (
                declaration_facts.packages,
                ("net_weight", "gross_weight", "package_count"),
            ),
            (
                declaration_facts.invoice,
                ("total_amount", "goods_value"),
            ),
            (
                declaration_facts.transport,
                ("mode", "vessel_or_vehicle", "route_from", "route_to"),
            ),
        )
        for group, field_names in gated_groups:
            for field_name in field_names:
                self._demote_unauthorized_selected_fact(
                    declaration_facts,
                    group,
                    field_name,
                    authorized,
                )
        for row in declaration_facts.packages.rows:
            if not self._package_row_from_authorized_source(row, authorized):
                if not any(existing.row_id == row.row_id for existing in declaration_facts.packages.review_only_rows):
                    declaration_facts.packages.review_only_rows.append(row.model_copy(deep=True))
        declaration_facts.packages.rows = [
            row
            for row in declaration_facts.packages.rows
            if self._package_row_from_authorized_source(row, authorized)
        ]

    def _demote_unauthorized_selected_fact(
        self,
        declaration_facts: DeclarationFactBundle,
        group: object,
        field_name: str,
        authorized: set[str],
    ) -> None:
        """Move an unauthorized selected fact to alternatives and try a replacement."""

        expected_key = {
            "net_weight": "package.net_weight",
            "gross_weight": "package.gross_weight",
            "package_count": "package.package_count",
            "total_amount": "invoice.total_amount",
            "goods_value": "invoice.goods_value",
            "mode": "transport.mode",
            "vessel_or_vehicle": "transport.vessel_or_vehicle",
            "route_from": "transport.route_from",
            "route_to": "transport.route_to",
        }[field_name]
        fact = getattr(group, field_name, None)
        if not isinstance(fact, DeclarationFact):
            return
        if self._fact_has_authorized_source(fact, authorized):
            return
        if isinstance(fact, DeclarationFact) and not any(
            self._declaration_fact_dedup_key(existing) == self._declaration_fact_dedup_key(fact)
            for existing in declaration_facts.alternatives
        ):
            declaration_facts.alternatives.append(fact.model_copy(deep=True))
        replacement = next(
            (
                alternative
                for alternative in declaration_facts.alternatives
                if alternative.key == (fact.key if isinstance(fact, DeclarationFact) else expected_key)
                and self._fact_has_authorized_source(alternative, authorized)
            ),
            None,
        )
        setattr(
            group,
            field_name,
            replacement.model_copy(deep=True) if replacement is not None else None,
        )

    def _current_shipment_source_keys(
        self,
        records: Sequence[DocumentRecord],
        primary_record: DocumentRecord,
        entity_links: Sequence[EntityGraphLink],
    ) -> set[str]:
        """Return filenames and stable IDs allowed to set packet logistics/value."""

        link_by_id = {
            link.source_entity_id: link.shipment_linkage
            for link in entity_links
            if link.source_entity_id
        }
        authorized: set[str] = set()
        primary_id = primary_record.document_id or primary_record.segment_id
        current_linkages = {item.value for item in CURRENT_SHIPMENT_LINKAGES}
        for record in records:
            record_id = record.document_id or record.segment_id
            keys = {
                item
                for item in (
                    record.filename,
                    record.parent_filename,
                    record_id,
                )
                if item
            }
            is_primary = record is primary_record or (
                bool(primary_id) and record_id == primary_id
            ) or record.role == DocumentRole.PRIMARY_GOODS_INVOICE
            if is_primary:
                authorized.update(keys)
                continue
            linkage = link_by_id.get(record_id or "", "")
            if linkage in current_linkages:
                authorized.update(keys)
        return authorized

    @staticmethod
    def _fact_source_keys(fact: DeclarationFact) -> set[str]:
        """Return filename and stable identity keys for one fact."""

        keys: set[str] = set()
        for anchor in fact.anchors:
            keys.update(
                item
                for item in (
                    anchor.source_document_id,
                    anchor.source_segment_id,
                    anchor.source_document,
                )
                if item
            )
        return keys

    @classmethod
    def _fact_has_authorized_source(
        cls,
        fact: DeclarationFact,
        authorized: set[str],
    ) -> bool:
        """Return whether a fact is anchored to a current-shipment source."""

        return bool(cls._fact_source_keys(fact) & authorized)

    @classmethod
    def _package_row_from_authorized_source(
        cls,
        row: PackageContainerRow,
        authorized: set[str],
    ) -> bool:
        """Return whether a package row is evidenced by an authorized source."""

        facts = row.facts()
        if not facts:
            return False
        return cls._fact_has_authorized_source(facts[0], authorized)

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

    def _field_aware_link_evidence_uses(
        self,
        record: DocumentRecord,
        bundle: DocumentBundle | None,
    ) -> list[DocumentEvidenceUse]:
        """Add valuation authority only when the source carries a typed charge."""

        uses = self._evidence_uses_for_document(record)
        if not self._charge_evidence_for_record(record, bundle):
            return uses
        return [
            DocumentEvidenceUse.VALUATION,
            *(use for use in uses if use is not DocumentEvidenceUse.VALUATION),
        ]

    def _link_evidence(
        self,
        record: DocumentRecord,
        field_path: str,
    ) -> list[EvidenceProvenance]:
        """Return compact provenance for document-link decisions."""

        if record.provenance:
            return [
                provenance.model_copy(
                    update={
                        "field_path": field_path,
                        "source_document_id": (
                            provenance.source_document_id or record.document_id or record.segment_id
                        ),
                    }
                )
                for provenance in record.provenance[:3]
            ]
        return [
            EvidenceProvenance(
                source_document=record.filename,
                source_document_id=record.document_id or record.segment_id,
                source_type="document_reconciliation",
                field_path=field_path,
                excerpt=record.title or record.document_type.value,
                confidence=record.confidence,
            )
        ]

    def _bundle_reference_tokens(self, bundle: DocumentBundle | None) -> set[str]:
        """Return normalized values from typed reference-number facts only."""

        if bundle is None:
            return set()
        tokens: set[str] = set()
        facts = bundle.declaration_facts
        typed_reference_facts = [
            *facts.reference_numbers.facts(),
            facts.invoice.invoice_number,
            facts.shipment.shipment_reference,
            facts.transport.container_number,
        ]
        for fact in typed_reference_facts:
            if fact is None or fact.value in (None, ""):
                continue
            token = self._normalise_reference_token(str(fact.value))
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
