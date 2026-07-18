# ruff: noqa
"""Conflict and missing-source warning helpers."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from customs_assistant.batch.document_intelligence.entity_graph import EntityGraphLink, LinkDecision

from customs_assistant.batch.document_intelligence.conflicts import (
    is_missing_value,
    normalize_conflict_value,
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
    DocumentOriginEvidence,
    DocumentRecord,
    DocumentRole,
    DocumentType,
    GoodsLineCandidate,
    TransportEvidence,
    ValuationEvidence,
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

logger = logging.getLogger(__name__)


class ReconcilerConflictMixin:
    """Mixin for conflict and missing-source warning helpers."""

    def _detect_declaration_fact_conflicts(
        self,
        facts: list[DeclarationFact],
    ) -> list[EvidenceConflict]:
        """Find conflicting values for the same declaration fact key."""

        by_key: dict[str, list[DeclarationFact]] = {}
        for fact in facts:
            by_key.setdefault(fact.key, []).append(fact)

        conflicts: list[EvidenceConflict] = []
        for key, key_facts in by_key.items():
            values: dict[str, list[DeclarationFact]] = {}
            missing_facts: list[DeclarationFact] = []
            for fact in key_facts:
                normalized = normalize_conflict_value(key, fact.value)
                if normalized.is_missing:
                    missing_facts.append(fact)
                    continue
                values.setdefault(f"{normalized.kind}:{normalized.key}", []).append(fact)
            has_missing_disagreement = bool(missing_facts) and bool(values) and any(fact.material for fact in key_facts)
            if len(values) <= 1 and not has_missing_disagreement:
                continue
            display_values = []
            seen_display_values: set[str] = set()
            if has_missing_disagreement:
                display_values.append("<missing>")
                seen_display_values.add("<missing>")
            for group in values.values():
                value = str(group[0].value)
                if value in seen_display_values:
                    continue
                display_values.append(value)
                seen_display_values.add(value)
            provenance = [anchor.to_provenance() for fact in key_facts for anchor in fact.anchors]
            source_values = self._source_value_summary_for_facts(key_facts)
            conflict_kind = "missing_data_disagreement" if has_missing_disagreement else "value_disagreement"
            conflicts.append(
                EvidenceConflict(
                    field_key=key,
                    values=display_values,
                    explanation=(
                        f"{conflict_kind}: conflicting declaration values were extracted for {key}: {source_values}."
                    ),
                    provenance=provenance,
                )
            )
        return conflicts

    @staticmethod
    def _source_value_summary_for_facts(facts: list[DeclarationFact]) -> str:
        """Return source filenames paired with declaration fact values."""

        parts: list[str] = []
        seen: set[tuple[str, str]] = set()
        for fact in facts:
            source = fact.anchors[0].source_document if fact.anchors else "unknown source"
            value = "<missing>" if is_missing_value(fact.value) else str(fact.value)
            key = (source, value)
            if key in seen:
                continue
            seen.add(key)
            parts.append(f"{source}: {value}")
        return "; ".join(parts)

    def _attach_declaration_conflicts(
        self,
        bundle: DeclarationFactBundle,
        conflicts: list[EvidenceConflict],
    ) -> None:
        """Attach conflict explanations to retained declaration facts."""

        if not conflicts:
            return
        by_key = {conflict.field_key: conflict for conflict in conflicts}
        for fact in bundle.all_facts():
            conflict = by_key.get(fact.key)
            if conflict and conflict.explanation not in fact.contradictions:
                fact.contradictions.append(conflict.explanation)

    def _detect_classification_code_conflicts(
        self,
        declaration_facts: DeclarationFactBundle,
        *,
        document_records: list[DocumentRecord],
        entity_links: Sequence[EntityGraphLink],
    ) -> list[EvidenceConflict]:
        """Detect unresolved conflicts between linked document tariff codes."""

        records_by_id = self._records_by_stable_id(document_records)
        records_by_name = self._records_by_display_name(document_records)
        links_by_entity_id: dict[str, list[EntityGraphLink]] = {}
        for link in entity_links:
            links_by_entity_id.setdefault(link.source_entity_id, []).append(link)
            links_by_entity_id.setdefault(link.target_entity_id, []).append(link)
        code_facts: list[tuple[int, str, DeclarationFact]] = []
        seen: set[tuple[str, str, str, int | None, int | None]] = set()
        for fact in (
            *declaration_facts.goods.facts(),
            *declaration_facts.alternatives,
        ):
            if not fact.key.casefold().endswith((".hs_code", ".document_hs_code")):
                continue
            code = re.sub(r"\D", "", str(fact.value or ""))
            if len(code) not in {6, 8, 10}:
                continue
            record = self._classification_record_for_fact(
                fact,
                records_by_id=records_by_id,
                records_by_name=records_by_name,
            )
            if not self._classification_code_fact_in_scope(
                record,
                links_by_entity_id=links_by_entity_id,
            ):
                continue
            source_document = self._first_fact_source_identity(fact)
            first_anchor = fact.anchors[0] if fact.anchors else None
            key = (
                fact.key,
                code,
                source_document,
                first_anchor.line_number if first_anchor else None,
                first_anchor.row_number if first_anchor else None,
            )
            if key in seen:
                continue
            seen.add(key)
            document_type = record.document_type if record is not None else DocumentType.UNKNOWN
            code_facts.append(
                (
                    self._classification_code_reliability_rank(document_type),
                    code,
                    fact,
                )
            )
        if not code_facts:
            return []

        strongest_rank = min(rank for rank, _, _ in code_facts)
        strongest_facts = [(code, fact) for rank, code, fact in code_facts if rank == strongest_rank]
        strongest_codes = list(dict.fromkeys(code for code, _ in strongest_facts))
        if len(strongest_codes) <= 1:
            return []

        provenance = [anchor.to_provenance() for _, fact in strongest_facts for anchor in fact.anchors]
        source_summary = self._classification_code_source_summary(strongest_facts)
        return [
            EvidenceConflict(
                field_key="goods.document_hs_code",
                values=strongest_codes,
                severity="review_required",
                explanation=(
                    "Linked classification evidence contains conflicting "
                    f"document HS/CN/TARIC codes at the same source-reliability tier: "
                    f"{source_summary}."
                ),
                provenance=provenance,
            )
        ]

    @staticmethod
    def _classification_code_fact_in_scope(
        record: DocumentRecord | None,
        *,
        links_by_entity_id: dict[str, list[EntityGraphLink]],
    ) -> bool:
        """Return whether a tariff-code fact may affect classification review.

        An unresolved record identity remains review-only and therefore stays
        visible to conflict review. It is never allowed to borrow another
        same-named record's link or source-reliability tier.
        """

        if not links_by_entity_id or record is None:
            return True
        source_ids = {identifier for identifier in (record.document_id, record.segment_id) if identifier}
        if not source_ids:
            return True
        links = [link for source_id in source_ids for link in links_by_entity_id.get(source_id, [])]
        if not links:
            return True
        for link in links:
            if link.decision is LinkDecision.REJECTED:
                continue
            if link.decision is LinkDecision.CANDIDATE:
                return True
            if link.decision is LinkDecision.APPROVED and DocumentEvidenceUse.CLASSIFICATION.value in link.usable_for:
                return True
        return False

    @staticmethod
    def _records_by_stable_id(
        records: list[DocumentRecord],
    ) -> dict[str, tuple[DocumentRecord, ...]]:
        """Index stable IDs without collapsing invalid duplicate records."""

        grouped: dict[str, list[DocumentRecord]] = {}
        for record in records:
            for identifier in (record.document_id, record.segment_id):
                if identifier:
                    grouped.setdefault(identifier, []).append(record)
        return {identifier: tuple(items) for identifier, items in grouped.items()}

    @staticmethod
    def _records_by_display_name(
        records: list[DocumentRecord],
    ) -> dict[str, tuple[DocumentRecord, ...]]:
        """Index legacy display names without collapsing duplicates."""

        grouped: dict[str, list[DocumentRecord]] = {}
        for record in records:
            if record.filename and not (record.document_id or record.segment_id):
                grouped.setdefault(record.filename, []).append(record)
        return {name: tuple(items) for name, items in grouped.items()}

    @staticmethod
    def _classification_record_for_fact(
        fact: DeclarationFact,
        *,
        records_by_id: dict[str, tuple[DocumentRecord, ...]],
        records_by_name: dict[str, tuple[DocumentRecord, ...]],
    ) -> DocumentRecord | None:
        """Resolve one fact to exactly one record using stable IDs first."""

        matches: dict[str, DocumentRecord] = {}
        for anchor in fact.anchors:
            stable_ids = tuple(
                identifier
                for identifier in (
                    anchor.source_document_id,
                    anchor.source_segment_id,
                )
                if identifier
            )
            if stable_ids:
                resolved_records = [
                    records_by_id[identifier][0]
                    for identifier in stable_ids
                    if len(records_by_id.get(identifier, ())) == 1
                ]
                stable_matches = {record.document_id or record.segment_id: record for record in resolved_records}
                record = (
                    next(iter(stable_matches.values()))
                    if len(stable_matches) == 1 and len(resolved_records) == len(stable_ids)
                    else None
                )
            else:
                legacy_matches = records_by_name.get(anchor.source_document, ())
                record = legacy_matches[0] if len(legacy_matches) == 1 else None
            if record is None:
                return None
            record_id = record.document_id or record.segment_id
            if not record_id:
                return None
            matches[record_id] = record
        return next(iter(matches.values())) if len(matches) == 1 else None

    @staticmethod
    def _classification_code_reliability_rank(document_type: DocumentType) -> int:
        """Return lower-is-stronger reliability rank for code conflict resolution."""

        if document_type in {
            DocumentType.COMMERCIAL_INVOICE,
            DocumentType.BILL_OF_LADING,
            DocumentType.PACKING_LIST,
            DocumentType.INSPECTION_CERTIFICATE,
            DocumentType.TECHNICAL_SHEET,
            DocumentType.BILL_OF_MATERIALS,
        }:
            return 0
        if document_type in {
            DocumentType.CUSTOMS_DECLARATION,
            DocumentType.TEMPORARY_STORAGE_DECLARATION,
            DocumentType.TRANSIT_DECLARATION,
            DocumentType.TRANSIT_ITEM_LIST,
            DocumentType.TRANSPORT_DOCUMENT,
            DocumentType.CMR,
            DocumentType.AIR_WAYBILL,
        }:
            return 1
        return 2

    @staticmethod
    def _first_fact_source_document(fact: DeclarationFact) -> str:
        """Return the first source document for a declaration fact."""

        for anchor in fact.anchors:
            if anchor.source_document:
                return anchor.source_document
        return ""

    @staticmethod
    def _first_fact_source_identity(fact: DeclarationFact) -> str:
        """Return immutable fact source ID with legacy display fallback."""

        for anchor in fact.anchors:
            identity = anchor.source_document_id or anchor.source_segment_id or anchor.source_document
            if identity:
                return identity
        return ""

    @staticmethod
    def _classification_code_source_summary(
        code_facts: list[tuple[str, DeclarationFact]],
    ) -> str:
        """Return source-code pairs for reviewer-facing conflict text."""

        parts: list[str] = []
        seen: set[tuple[str, str]] = set()
        for code, fact in code_facts:
            source = ReconcilerConflictMixin._first_fact_source_document(fact) or "unknown source"
            key = (source, code)
            if key in seen:
                continue
            seen.add(key)
            parts.append(f"{source}: {code}")
        return "; ".join(parts)

    def _attach_missing_source_warnings(
        self,
        bundle: DeclarationFactBundle,
        *,
        document_record: DocumentRecord | None = None,
        document_records: list[DocumentRecord] | None = None,
        primary_record: DocumentRecord | None = None,
    ) -> None:
        """Attach post-merge missing-source warnings to material goods facts."""

        if not bundle.goods.lines:
            return
        warnings: list[DeclarationMissingSourceWarning] = []
        has_goods_value = bundle.invoice.goods_value is not None or any(
            line.value is not None for line in bundle.goods.lines
        )
        if not has_goods_value:
            warnings.append(
                DeclarationMissingSourceWarning(
                    field_key="invoice.goods_value",
                    message="Commercial invoice goods value has not been sourced.",
                    expected_sources=[DocumentType.COMMERCIAL_INVOICE],
                    related_fact_keys=["goods.description"],
                )
            )
        has_origin = bundle.countries.origin_country is not None or any(
            line.origin_country is not None for line in bundle.goods.lines
        )
        if not has_origin:
            warnings.append(
                DeclarationMissingSourceWarning(
                    field_key="country.origin_country",
                    message="Country of origin has not been sourced for the goods.",
                    expected_sources=[
                        DocumentType.COMMERCIAL_INVOICE,
                        DocumentType.PROOF_OF_ORIGIN,
                    ],
                    related_fact_keys=["goods.description"],
                )
            )
        if bundle.packages.package_count is None:
            warnings.append(
                DeclarationMissingSourceWarning(
                    field_key="package.package_count",
                    message="Package count or packing evidence has not been sourced.",
                    expected_sources=[DocumentType.PACKING_LIST],
                    related_fact_keys=["goods.description"],
                )
            )
        records = document_records or ([document_record] if document_record else [])
        effective_primary = primary_record or next(
            (record for record in records if record.role == DocumentRole.PRIMARY_GOODS_INVOICE),
            None,
        )
        if effective_primary is None:
            warnings.append(
                DeclarationMissingSourceWarning(
                    field_key="document.primary_goods_document",
                    message="Goods were extracted from a supporting document rather than the primary commercial invoice.",
                    expected_sources=[DocumentType.COMMERCIAL_INVOICE],
                    severity="review_required",
                    related_fact_keys=["goods.description"],
                )
            )
        if not warnings:
            return
        bundle.missing_source_warnings.extend(warnings)
        for line in bundle.goods.lines:
            for fact in line.facts():
                if fact.material:
                    fact.missing_source_warnings.extend(warning.model_copy(deep=True) for warning in warnings)

    def _detect_document_conflicts(
        self,
        records: list[DocumentRecord],
        primary_record: DocumentRecord | None,
        all_goods: list[GoodsLineCandidate],
        merged_goods: list[GoodsLineCandidate],
    ) -> list[EvidenceConflict]:
        """Detect shipment-level document contradictions or review risks."""

        conflicts: list[EvidenceConflict] = []
        commercial_records = [record for record in records if record.role == DocumentRole.PRIMARY_GOODS_INVOICE]
        if len(commercial_records) > 1:
            conflicts.append(
                EvidenceConflict(
                    field_key="document.primary_goods_document",
                    values=[record.filename for record in commercial_records],
                    explanation="Multiple commercial invoices were detected.",
                )
            )
        support_goods = [
            candidate for candidate in all_goods if candidate.source_document_type != DocumentType.COMMERCIAL_INVOICE
        ]
        commercial_goods = {
            candidate.description.casefold()
            for candidate in all_goods
            if candidate.source_document_type == DocumentType.COMMERCIAL_INVOICE
        }
        unmatched_support_goods = [
            candidate.description
            for candidate in support_goods
            if candidate.description.casefold() not in commercial_goods
        ]
        if primary_record and unmatched_support_goods:
            conflicts.append(
                EvidenceConflict(
                    field_key="goods.description",
                    values=unmatched_support_goods,
                    explanation=("Supporting documents mention goods not matched to the commercial invoice."),
                )
            )
        if not primary_record and merged_goods:
            conflicts.append(
                EvidenceConflict(
                    field_key="document.primary_goods_document",
                    values=[candidate.description for candidate in merged_goods],
                    explanation=("Goods were detected, but no commercial goods invoice was identified."),
                )
            )
        return conflicts
