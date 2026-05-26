# ruff: noqa
"""Conflict and missing-source warning helpers."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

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
    DocumentInput,
    DocumentLink,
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
