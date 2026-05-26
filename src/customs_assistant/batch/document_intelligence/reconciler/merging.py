# ruff: noqa
"""Shipment-level merge and primary document selection helpers."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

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
from customs_assistant.observability import record_metric_tag

logger = logging.getLogger(__name__)


class ReconcilerMergingMixin:
    """Mixin for shipment-level merge and primary document selection helpers."""

    def _bundle_id(self, filenames: list[str]) -> str:
        """Return stable short bundle id from source filenames."""

        seed = "|".join(sorted(name for name in filenames if name))
        digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12]
        return f"docbundle-{digest}"

    def _select_primary_document(
        self,
        records: list[DocumentRecord],
        inputs: list[DocumentInput],
    ) -> DocumentRecord | None:
        """Select the best primary commercial goods document."""

        commercial = [record for record in records if record.role == DocumentRole.PRIMARY_GOODS_INVOICE]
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
            selected = sorted(
                commercial,
                key=lambda record: record.confidence,
                reverse=True,
            )[0]
            self._emit_primary_selection_event(
                "primary_selected_by_confidence",
                commercial_invoice_count=len(commercial),
                selected_confidence=selected.confidence,
            )
            return selected
        primary_names = {document.filename for document in inputs if document.is_primary}
        for record in records:
            if record.filename in primary_names and record.role != DocumentRole.IGNORE:
                if record.role == DocumentRole.SUPPORTING_TRANSPORT:
                    self._emit_primary_selection_event(
                        "primary_not_found_only_transport_marked",
                        commercial_invoice_count=0,
                    )
                    return None
                self._emit_primary_selection_event(
                    "primary_selected_explicit_user_choice",
                    commercial_invoice_count=0,
                    selected_role=record.role.value,
                )
                return record
        self._emit_primary_selection_event(
            "primary_not_found_missing_ci",
            commercial_invoice_count=0,
        )
        return None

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
        """Deduplicate goods candidates, preferring commercial invoice evidence."""

        merged: dict[str, GoodsLineCandidate] = {}
        for candidate in candidates:
            key = candidate.description.casefold()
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

    def _merge_valuation_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> ValuationEvidence:
        """Merge valuation evidence from document-level bundles."""

        evidence = ValuationEvidence()
        missing_seen: set[str] = set()
        for bundle in bundles:
            if evidence.goods_value is None and bundle.valuation_evidence.goods_value:
                evidence.goods_value = bundle.valuation_evidence.goods_value
            if evidence.incoterm is None and bundle.valuation_evidence.incoterm:
                evidence.incoterm = bundle.valuation_evidence.incoterm
            evidence.freight_amounts.extend(bundle.valuation_evidence.freight_amounts)
            evidence.insurance_amounts.extend(bundle.valuation_evidence.insurance_amounts)
            for missing in bundle.valuation_evidence.missing_fields:
                if missing not in missing_seen:
                    evidence.missing_fields.append(missing)
                    missing_seen.add(missing)
        return evidence

    def _merge_origin_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> DocumentOriginEvidence:
        """Merge origin evidence from document-level bundles."""

        evidence = DocumentOriginEvidence()
        missing_seen: set[str] = set()
        for bundle in bundles:
            origin = bundle.origin_evidence
            if evidence.claimed_origin is None and origin.claimed_origin:
                evidence.claimed_origin = origin.claimed_origin
            if evidence.dispatch_country is None and origin.dispatch_country:
                evidence.dispatch_country = origin.dispatch_country
            if evidence.proof_type is None and origin.proof_type:
                evidence.proof_type = origin.proof_type
            if evidence.supplier_declaration is None and origin.supplier_declaration:
                evidence.supplier_declaration = origin.supplier_declaration
            evidence.bom_facts.extend(origin.bom_facts)
            for missing in origin.missing_fields:
                if missing not in missing_seen:
                    evidence.missing_fields.append(missing)
                    missing_seen.add(missing)
        return evidence

    def _merge_transport_evidence(
        self,
        bundles: list[DocumentBundle],
    ) -> TransportEvidence:
        """Merge transport evidence from document-level bundles."""

        evidence = TransportEvidence()
        for bundle in bundles:
            transport = bundle.transport_evidence
            if evidence.route_from is None and transport.route_from:
                evidence.route_from = transport.route_from
            if evidence.route_to is None and transport.route_to:
                evidence.route_to = transport.route_to
            evidence.freight_amounts.extend(transport.freight_amounts)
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
    ) -> DeclarationFactBundle:
        """Merge declaration facts from document-level bundles."""

        merged = DeclarationFactBundle()
        source_types_by_document = {
            record.filename: record.document_type for bundle in bundles for record in bundle.documents
        }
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
            )

        for bundle in bundles:
            declaration = bundle.declaration_facts
            merged.goods.lines.extend(line.model_copy(deep=True) for line in declaration.goods.lines)
            existing_alternative_keys = {self._declaration_fact_dedup_key(fact) for fact in merged.alternatives}
            for fact in declaration.alternatives:
                key = self._declaration_fact_dedup_key(fact)
                if key in existing_alternative_keys:
                    continue
                merged.alternatives.append(fact.model_copy(deep=True))
                existing_alternative_keys.add(key)
            merged.conflicts.extend(conflict.model_copy(deep=True) for conflict in declaration.conflicts)

        self._attach_declaration_conflicts(merged, merged.conflicts)
        return merged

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
    ) -> None:
        """Merge one declaration fact group with source-priority policy."""

        for field_name in type(target).model_fields:
            candidates = [incoming for source in sources if (incoming := getattr(source, field_name)) is not None]
            if not candidates:
                continue
            field_key = candidates[0].key
            result = merge_declaration_fact_candidates(
                field_key,
                candidates,
                source_types_by_document,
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

    def _build_document_links(
        self,
        records: list[DocumentRecord],
        primary_record: DocumentRecord | None,
    ) -> list[DocumentLink]:
        """Build simple supporting-document links to the primary document."""

        if primary_record is None:
            return []
        links: list[DocumentLink] = []
        for record in records:
            if record.filename == primary_record.filename:
                continue
            links.append(
                DocumentLink(
                    source_filename=record.filename,
                    target_filename=primary_record.filename,
                    relation="supports_primary_goods_document",
                    confidence=min(record.confidence, primary_record.confidence),
                    evidence=record.provenance,
                )
            )
        return links
