"""Authoritative batch decision pipeline for validated document bundles."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Protocol

from pydantic import BaseModel, Field

from customs_assistant.batch.decision_synthesis import (
    BatchDecisionSynthesis,
    build_batch_decision_synthesis,
)
from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationDecisionStatus,
    DeclarationClassificationProvider,
    DeclarationClassificationWorkbench,
    DeclarationDocumentCodeExpansionProvider,
    classify_declaration_lines,
)
from customs_assistant.batch.declaration_completeness import (
    DeclarationCompletenessResolution,
    build_declaration_completeness_resolution,
)
from customs_assistant.batch.declaration_lines import (
    NormalizedDeclarationLine,
    normalize_declaration_lines,
)
from customs_assistant.batch.declaration_origin import (
    DeclarationOriginLineContext,
    DeclarationOriginPreferenceResult,
    DeclarationOriginRuleProvider,
    determine_declaration_origin_preference,
)
from customs_assistant.batch.declaration_valuation import (
    declaration_valuation_shipment_input_from_bundle,
    value_declaration_lines,
)
from customs_assistant.batch.document_intelligence.models import (
    DeclarationFact,
    DocumentBundle,
)
from customs_assistant.batch.filing_readiness import update_filing_readiness
from customs_assistant.batch.models import BatchJob, ItemStatus, ProcessedLineItem
from customs_assistant.batch.taric_enrichment import DeclarationTaricEnrichment
from customs_assistant.batch.trade_dates import parse_trade_document_date
from customs_assistant.batch.valuation_readiness import build_method_a_evidence_profile
from customs_assistant.core.countries import normalize_country_code
from customs_assistant.core.declaration_intake import DeclarationEvidenceLineage
from customs_assistant.core.models import Alternative, ConfidenceLevel, ValuationResult
from customs_assistant.valuation.declaration_worksheet import (
    DeclarationValuationLineWorksheet,
    DeclarationValuationProvider,
    DeclarationValuationWorksheet,
)


logger = logging.getLogger(__name__)


class AsyncRateLimiter(Protocol):
    """Minimal async rate limiter contract used by the decision pipeline."""

    async def acquire(self) -> None:
        """Wait until one unit of work can proceed.

        Returns:
            None.
        """


class RegulatoryContextExtractor(Protocol):
    """Callable contract for mapping valuation output to regulatory context."""

    def __call__(
        self,
        result: ValuationResult,
        item: ProcessedLineItem,
        *,
        language: str,
    ) -> tuple[list[str], list[str]]:
        """Extract regulatory warnings and citations.

        Args:
            result: Valuation result containing duty and measure context.
            item: Batch UI adapter item being populated.
            language: UI language code.

        Returns:
            Tuple of warning strings and citation strings.
        """


class BatchDecisionPipelineResult(BaseModel):
    """Hardened batch decision outputs plus UI-compatible line items.

    Args:
        normalized_lines: Declaration lines normalized from the document bundle.
        classification_workbenches: Per-line classification reviewer workbenches.
        valuation_worksheet: Shipment valuation worksheet, when valuation can run.
        origin_preferences: Per-line origin preference determinations.
        taric_enrichments: Per-line TARIC enrichment results, when available.
        completeness_resolution: Declaration completeness result, when available.
        processed_items: UI-grid compatibility items mapped from hardened outputs.
        synthesis: Shipment-level broker decision synthesis.
    """

    normalized_lines: list[NormalizedDeclarationLine] = Field(default_factory=list)
    classification_workbenches: list[DeclarationClassificationWorkbench] = Field(default_factory=list)
    valuation_worksheet: DeclarationValuationWorksheet | None = None
    origin_preferences: list[DeclarationOriginPreferenceResult] = Field(default_factory=list)
    taric_enrichments: list[DeclarationTaricEnrichment] = Field(default_factory=list)
    completeness_resolution: DeclarationCompletenessResolution | None = None
    processed_items: list[ProcessedLineItem] = Field(default_factory=list)
    synthesis: BatchDecisionSynthesis


class BatchDecisionPipeline:
    """Run the authoritative document-bundle batch decision workflow."""

    def __init__(
        self,
        *,
        origin_rule_provider: DeclarationOriginRuleProvider | None = None,
        default_valuation_provider: DeclarationValuationProvider | None = None,
        rate_limiter: AsyncRateLimiter | None = None,
        regulatory_context_extractor: RegulatoryContextExtractor | None = None,
    ) -> None:
        """Initialize the decision pipeline.

        Args:
            origin_rule_provider: Optional provider for deterministic origin PSR lookup.
            default_valuation_provider: Optional fallback valuation provider.
            rate_limiter: Optional async limiter used before classifier calls.
            regulatory_context_extractor: Optional callable that maps valuation
                results to regulatory warnings/citations for the batch grid.

        Returns:
            None.
        """

        self.origin_rule_provider = origin_rule_provider
        self.default_valuation_provider = default_valuation_provider
        self.rate_limiter = rate_limiter
        self.regulatory_context_extractor = regulatory_context_extractor

    async def run(
        self,
        *,
        job: BatchJob,
        document_bundle: DocumentBundle,
        language: str = "en",
        classifier: DeclarationClassificationProvider | None = None,
        document_code_expansion_provider: DeclarationDocumentCodeExpansionProvider | None = None,
        valuation_provider: DeclarationValuationProvider | None = None,
        origin_rule_provider: DeclarationOriginRuleProvider | None = None,
    ) -> BatchDecisionPipelineResult:
        """Run the hardened document-bundle decision path.

        Args:
            job: Batch job carrying workflow configuration and lineage.
            document_bundle: Validated document bundle with declaration facts.
            language: UI/classification language code.
            classifier: Optional declaration classifier provider.
            document_code_expansion_provider: Optional provider for expanding
                document-supplied CN codes to TARIC candidates.
            valuation_provider: Optional declaration valuation provider.
            origin_rule_provider: Optional origin PSR provider for this run.

        Returns:
            Hardened outputs and UI-compatible processed line items.

        Raises:
            pydantic.ValidationError: If downstream typed contracts reject data.
            ValueError: If valuation inputs contain invalid declaration values.
        """

        shipment_id = document_bundle.bundle_id or job.job_id
        source_document_types = {
            document.filename: document.document_type
            for document in document_bundle.documents
        }
        normalization = normalize_declaration_lines(
            document_bundle.declaration_facts,
            source_document_types=source_document_types,
            primary_goods_document=document_bundle.primary_goods_document,
            document_links=document_bundle.document_links,
        )
        lines = normalization.lines
        job.document_bundle = document_bundle
        job.invoice_date = job.invoice_date or _invoice_date_from_bundle(document_bundle)
        _publish_normalized_line_progress(job, lines)

        if self.rate_limiter is not None:
            for _line in lines:
                await self.rate_limiter.acquire()

        workbenches = await classify_declaration_lines(
            lines,
            classifier=classifier,
            document_code_expansion_provider=document_code_expansion_provider,
            language=language,
        ) if lines else []
        classified_lines = _lines_with_selected_classification(lines, workbenches)
        origin_preferences = await self._determine_origin_preferences(
            classified_lines,
            job=job,
            bundle=document_bundle,
            rule_provider=origin_rule_provider,
        )
        processed_items = self._processed_items_from_declaration(
            classified_lines,
            workbenches=workbenches,
            origin_preferences=origin_preferences,
            job=job,
        )
        valuation_worksheet = await self._value_declaration_lines(
            classified_lines,
            items=processed_items,
            job=job,
            bundle=document_bundle,
            valuation_provider=valuation_provider,
        )
        valuation_by_line = _valuation_line_map(valuation_worksheet)
        for item in processed_items:
            valuation_line = valuation_by_line.get(item.line_id or "")
            if valuation_line is not None:
                self._apply_declaration_valuation_to_item(
                    item,
                    valuation_line,
                    language=language,
                )
            elif job.invoice_date is None:
                item.valuation_confidence = ConfidenceLevel.LOW
                item.error_message = "Invoice date is required before declaration valuation."
                _append_missing(item, "invoice_date")

        taric_enrichments: list[DeclarationTaricEnrichment] = []
        completeness_resolution = build_declaration_completeness_resolution(
            shipment_id=shipment_id,
            lines=classified_lines,
            classifications=workbenches,
            taric_enrichments=taric_enrichments,
            origin_preferences=origin_preferences,
            valuation_worksheet=valuation_worksheet,
        )
        self._finalize_item_statuses(
            processed_items,
            workbenches=workbenches,
            origin_preferences=origin_preferences,
            valuation_worksheet=valuation_worksheet,
            taric_enrichments=taric_enrichments,
            completeness_resolution=completeness_resolution,
        )
        synthesis = build_batch_decision_synthesis(
            shipment_id=shipment_id,
            normalized_lines=classified_lines,
            document_facts=document_bundle.declaration_facts,
            processed_items=processed_items,
            classification_workbenches=workbenches,
            origin_preferences=origin_preferences,
            valuation_worksheet=valuation_worksheet,
            taric_enrichments=taric_enrichments,
            completeness_resolution=completeness_resolution,
        )
        _apply_synthesis_reasoning(processed_items, synthesis)
        return BatchDecisionPipelineResult(
            normalized_lines=classified_lines,
            classification_workbenches=workbenches,
            valuation_worksheet=valuation_worksheet,
            origin_preferences=origin_preferences,
            taric_enrichments=taric_enrichments,
            completeness_resolution=completeness_resolution,
            processed_items=processed_items,
            synthesis=synthesis,
        )

    async def _determine_origin_preferences(
        self,
        lines: list[NormalizedDeclarationLine],
        *,
        job: BatchJob,
        bundle: DocumentBundle,
        rule_provider: DeclarationOriginRuleProvider | None,
    ) -> list[DeclarationOriginPreferenceResult]:
        contexts = [
            _origin_context_from_line(line, job=job, bundle=bundle)
            for line in lines
            if _digits(line.hs_code or "")
        ]
        if not contexts:
            return []
        provider = rule_provider or self.origin_rule_provider
        return list(
            await asyncio.gather(
                *(
                    determine_declaration_origin_preference(
                        context,
                        rule_provider=provider,
                    )
                    for context in contexts
                )
            )
        )

    async def _value_declaration_lines(
        self,
        lines: list[NormalizedDeclarationLine],
        *,
        items: list[ProcessedLineItem],
        job: BatchJob,
        bundle: DocumentBundle,
        valuation_provider: DeclarationValuationProvider | None,
    ) -> DeclarationValuationWorksheet | None:
        if not lines:
            return None
        try:
            shipment = declaration_valuation_shipment_input_from_bundle(
                bundle,
                fallback_shipment_id=job.job_id,
            )
        except ValueError:
            return None
        job.invoice_date = job.invoice_date or shipment.invoice_date
        method_a_evidence = build_method_a_evidence_profile(item=items[0], job=job) if items else None
        if method_a_evidence is not None:
            shipment = shipment.model_copy(
                update={"method_a_evidence": method_a_evidence},
                deep=True,
            )
        provider = valuation_provider or self.default_valuation_provider
        return await value_declaration_lines(
            lines,
            shipment,
            orchestrator=provider,
        )

    def _processed_items_from_declaration(
        self,
        lines: list[NormalizedDeclarationLine],
        *,
        workbenches: list[DeclarationClassificationWorkbench],
        origin_preferences: list[DeclarationOriginPreferenceResult],
        job: BatchJob,
    ) -> list[ProcessedLineItem]:
        workbench_by_line = {workbench.line_id: workbench for workbench in workbenches}
        origin_by_line = {origin.line_id: origin for origin in origin_preferences}
        return [
            _processed_item_from_declaration(
                line,
                workbench=workbench_by_line[line.line_id],
                origin=origin_by_line.get(line.line_id),
                line_number=index,
                job=job,
            )
            for index, line in enumerate(lines, 1)
        ]

    def _apply_declaration_valuation_to_item(
        self,
        item: ProcessedLineItem,
        valuation_line: DeclarationValuationLineWorksheet,
        *,
        language: str,
    ) -> None:
        result = valuation_line.valuation_result
        item.declaration_valuation_worksheet = valuation_line
        item.customs_value = float(result.customs_value)
        item.valuation_method_used = result.valuation_method
        item.valuation_confidence = result.confidence or ConfidenceLevel.MEDIUM
        item.valuation_decision_id = result.decision_id
        item.valuation_model_provider = result.model_provider
        item.valuation_model_id = result.model_id
        item.valuation_prompt_sha = result.prompt_sha
        item.valuation_taric_version = result.taric_version
        item.valuation_decided_at = result.decided_at
        item.valuation_correlation_id = result.correlation_id
        item.valuation_cascade_review = valuation_line.cascade_review
        item.invoice_value = float(valuation_line.valuation_input.base_price)
        item.currency = valuation_line.valuation_input.currency
        item.valuation_review_required_assumptions = list(
            valuation_line.valuation_input.review_required_assumptions
        )
        if self.regulatory_context_extractor is not None:
            item.regulatory_warnings, item.regulatory_citations = self.regulatory_context_extractor(
                result,
                item,
                language=language,
            )
        if item.preference_eligible:
            item.duty_rate = 0.0
            item.duty_amount = 0.0
        else:
            item.duty_rate = float(result.duty_rate) if result.duty_rate is not None else None
            item.duty_amount = float(result.duty_amount) if result.duty_amount is not None else None
        if valuation_line.duty.status == "manual_required":
            item.duty_amount = None
        for action in valuation_line.review_actions:
            if action.blocking:
                _append_missing(item, action.field_path or action.action_id)
        for missing in result.missing_information:
            _append_missing(item, missing)
        if result.finality in {"blocked", "requires_input", "requires_review"} and result.fallback_reason:
            item.error_message = result.fallback_reason

    def _finalize_item_statuses(
        self,
        items: list[ProcessedLineItem],
        *,
        workbenches: list[DeclarationClassificationWorkbench],
        origin_preferences: list[DeclarationOriginPreferenceResult],
        valuation_worksheet: DeclarationValuationWorksheet | None,
        taric_enrichments: list[DeclarationTaricEnrichment],
        completeness_resolution: DeclarationCompletenessResolution | None,
    ) -> None:
        workbench_by_line = {workbench.line_id: workbench for workbench in workbenches}
        origin_by_line = {origin.line_id: origin for origin in origin_preferences}
        valuation_by_line = _valuation_line_map(valuation_worksheet)
        taric_by_line = {taric.line_id: taric for taric in taric_enrichments}
        completeness_by_line = {
            line.line_id: line
            for line in (completeness_resolution.lines if completeness_resolution else [])
        }
        for item in items:
            update_filing_readiness(item)
            line_id = item.line_id or ""
            has_blockers = _has_blocking_reviewer_actions(
                item,
                workbench=workbench_by_line.get(line_id),
                origin=origin_by_line.get(line_id),
                valuation_line=valuation_by_line.get(line_id),
                taric=taric_by_line.get(line_id),
                completeness_line=completeness_by_line.get(line_id),
            )
            item.status = ItemStatus.REQUIRES_INPUT if has_blockers else ItemStatus.SUCCESS


def _declaration_evidence_ids(lineage: list[DeclarationEvidenceLineage]) -> list[str]:
    return [record.evidence_id for record in lineage]


def _declaration_source_types(lineage: list[DeclarationEvidenceLineage]) -> list[str]:
    return [record.source_type for record in lineage]


def _declaration_lineage_json(lineage: list[DeclarationEvidenceLineage]) -> list[str]:
    return [
        record.model_dump_json(by_alias=False, exclude_none=True)
        for record in lineage
    ]


def _publish_normalized_line_progress(
    job: BatchJob,
    lines: list[NormalizedDeclarationLine],
) -> None:
    """Expose normalized document-bundle lines before slow decision work starts."""

    job.normalized_declaration_lines = lines
    job.total_items = len(lines)
    job.processed_items = 0
    job.items = [
        _pending_processed_item_from_declaration(line, line_number=index, job=job)
        for index, line in enumerate(lines, 1)
    ]


def _invoice_date_from_bundle(bundle: DocumentBundle) -> date | None:
    facts = getattr(bundle, "declaration_facts", None)
    invoice = getattr(facts, "invoice", None)
    fact = getattr(invoice, "invoice_date", None)
    raw_value = getattr(fact, "value", None)
    if isinstance(raw_value, date):
        return raw_value
    if isinstance(raw_value, dict):
        parsed = raw_value.get("parsed_date")
        if parsed:
            try:
                return date.fromisoformat(str(parsed))
            except ValueError:
                return None
        raw_value = raw_value.get("raw_date")
    if raw_value is None:
        return None
    parsed_date = parse_trade_document_date(str(raw_value))
    return parsed_date.parsed_date if parsed_date.is_reliable else None


def _lines_with_selected_classification(
    lines: list[NormalizedDeclarationLine],
    workbenches: list[DeclarationClassificationWorkbench],
) -> list[NormalizedDeclarationLine]:
    workbench_by_line = {workbench.line_id: workbench for workbench in workbenches}
    updated_lines: list[NormalizedDeclarationLine] = []
    for line in lines:
        workbench = workbench_by_line[line.line_id]
        selected = _selected_workbench_candidate(workbench)
        selected_code = _digits(selected.taric_code) if selected is not None else _digits(line.hs_code or "")
        updated_lines.append(
            line.model_copy(update={"hs_code": selected_code or line.hs_code}, deep=True)
        )
    return updated_lines


def _selected_workbench_candidate(
    workbench: DeclarationClassificationWorkbench,
) -> DeclarationClassificationCandidate | None:
    decision_code = _digits(workbench.decision.selected_taric_code or "")
    if decision_code:
        for candidate in workbench.candidates:
            if _digits(candidate.taric_code) == decision_code:
                return candidate
    for candidate in workbench.candidates:
        if candidate.selected:
            return candidate
    return workbench.candidates[0] if workbench.candidates else None


def _origin_context_from_line(
    line: NormalizedDeclarationLine,
    *,
    job: BatchJob,
    bundle: DocumentBundle,
) -> DeclarationOriginLineContext:
    facts = getattr(bundle, "declaration_facts", None)
    countries = getattr(facts, "countries", None)
    transport = getattr(facts, "transport", None)
    source_country = line.origin_country or _fact_text(getattr(countries, "origin_country", None))
    destination_market = (
        job.target_market
        or _fact_text(getattr(countries, "destination_country", None))
        or ("EU" if job.trade_direction in {None, "import"} else None)
    )
    direct_transport_fact = _fact_text(getattr(transport, "direct_transport", None))
    direct_transport_evidence = [
        value
        for value in (
            direct_transport_fact,
            *(job.supporting_context.direct_transport_evidence if job.supporting_context else []),
        )
        if value
    ]
    direct_transport = None
    if direct_transport_fact or (job.supporting_context and job.supporting_context.direct_transport_hint is True):
        direct_transport = True
    return DeclarationOriginLineContext(
        line_id=line.line_id,
        taric_code=_digits(line.hs_code or ""),
        description=line.description,
        source_country=source_country,
        destination_market=destination_market,
        agreement_slug=job.trade_agreement,
        product_value=_decimal_from_text(line.value),
        value_basis="exw",
        total_weight_kg=_decimal_from_text(line.net_mass),
        direct_transport=direct_transport,
        direct_transport_evidence=direct_transport_evidence,
    )


def _processed_item_from_declaration(
    line: NormalizedDeclarationLine,
    *,
    workbench: DeclarationClassificationWorkbench,
    origin: DeclarationOriginPreferenceResult | None,
    line_number: int,
    job: BatchJob,
) -> ProcessedLineItem:
    selected = _selected_workbench_candidate(workbench)
    selected_code = _digits(selected.taric_code) if selected is not None else _digits(line.hs_code or "")
    item = ProcessedLineItem(
        line_number=line_number,
        line_id=line.line_id,
        description=line.description,
        extraction_confidence=line.confidence,
        source_provenance=[reference.to_provenance() for reference in line.document_references],
        invoice_value=_float_or_none(_decimal_from_text(line.value)),
        currency=line.currency,
        quantity=line.quantity,
        unit=line.unit,
        incoterm=_display_incoterm(job),
        origin_country=line.origin_country,
        missing_information=[
            warning.field_key for warning in line.missing_source_warnings
        ],
        manual_signoff_required=any(control.blocking for control in line.controls),
        declaration_evidence_ids=_declaration_evidence_ids(
            job.declaration_evidence_lineage
        ),
        declaration_source_types=_declaration_source_types(
            job.declaration_evidence_lineage
        ),
        declaration_lineage_json=_declaration_lineage_json(
            job.declaration_evidence_lineage
        ),
    )
    item.taric_code = selected_code or None
    item.taric_description = selected.description if selected is not None else ""
    item.classification_reasoning = workbench.gir_reasoning
    item.confidence_reasoning = workbench.confidence_reasoning
    item.missing_classification_attributes = list(workbench.missing_classification_attributes)
    item.classification_confidence = workbench.confidence
    item.legal_notes = list(workbench.legal_notes)
    item.alternatives = [
        Alternative(
            code=candidate.taric_code,
            description=candidate.description,
            reason_rejected=candidate.reasoning,
        )
        for candidate in workbench.candidates
        if _digits(candidate.taric_code) != selected_code
    ]
    item.classification_candidate_confirmed = (
        workbench.decision.status is DeclarationClassificationDecisionStatus.APPROVED
    )
    item.reviewer_candidate_code = selected_code or None
    item.reviewer_candidate_description = selected.description if selected is not None else None
    item.reviewer_candidate_reasoning = selected.reasoning if selected is not None else None
    if workbench.clarification_required and workbench.clarification_question:
        item.clarification_needed = workbench.clarification_question
    for action in workbench.review_actions:
        if action.blocking:
            _append_missing(item, action.action_id)
    if origin is not None:
        _apply_declaration_origin_to_item(item, origin)
    return item


def _pending_processed_item_from_declaration(
    line: NormalizedDeclarationLine,
    *,
    line_number: int,
    job: BatchJob,
) -> ProcessedLineItem:
    """Build a stable pending UI row while the hardened pipeline is still running."""

    return ProcessedLineItem(
        line_number=line_number,
        line_id=line.line_id,
        description=line.description,
        extraction_confidence=line.confidence,
        source_provenance=[reference.to_provenance() for reference in line.document_references],
        invoice_value=_float_or_none(_decimal_from_text(line.value)),
        currency=line.currency,
        quantity=line.quantity,
        unit=line.unit,
        incoterm=_display_incoterm(job),
        origin_country=line.origin_country,
        missing_information=[
            warning.field_key for warning in line.missing_source_warnings
        ],
        manual_signoff_required=any(control.blocking for control in line.controls),
        declaration_evidence_ids=_declaration_evidence_ids(
            job.declaration_evidence_lineage
        ),
        declaration_source_types=_declaration_source_types(
            job.declaration_evidence_lineage
        ),
        declaration_lineage_json=_declaration_lineage_json(
            job.declaration_evidence_lineage
        ),
        status=ItemStatus.PENDING,
        classification_reasoning=(
            "Document-bundle decision pipeline is processing this normalized declaration line."
        ),
    )


def _apply_declaration_origin_to_item(
    item: ProcessedLineItem,
    origin: DeclarationOriginPreferenceResult,
) -> None:
    item.preference_eligible = origin.preference_eligible
    item.preference_agreement = origin.agreement_name or origin.agreement_slug
    item.origin_rule = origin.selected_rule.rule_text if origin.selected_rule else None
    item.origin_reasoning = origin.explanation or origin.summary
    item.origin_flow_status = origin.status.value
    item.origin_evidence = [value for value in (origin.summary, origin.explanation) if value]
    origin_country_review_required = _apply_origin_country_mapping(item, origin)
    item.origin_citations = [
        citation.citation for citation in origin.treaty_citations if citation.citation
    ]
    for missing in [*origin.required_evidence, *origin.missing_evidence]:
        _append_missing(item, missing)
    item.origin_review_required = origin_country_review_required or bool(
        origin.blocking_reasons or origin.required_evidence
    )
    item.requires_proof_review = "proof_or_licence_present" in origin.required_evidence
    if origin.finality == "final":
        item.origin_confidence = ConfidenceLevel.HIGH
    elif origin.required_evidence or origin.blocking_reasons:
        item.origin_confidence = ConfidenceLevel.LOW
    else:
        item.origin_confidence = ConfidenceLevel.MEDIUM


def _apply_origin_country_mapping(
    item: ProcessedLineItem,
    origin: DeclarationOriginPreferenceResult,
) -> bool:
    """Normalize and repair the final item origin country.

    Args:
        item: Processed line item being assembled for the UI/export surface.
        origin: Deterministic origin result for the same declaration line.

    Returns:
        True when missing or invalid origin country still requires review.
    """

    existing_value = item.origin_country
    existing_normalized = _normalized_origin_country(existing_value)
    source_value = origin.source_country
    source_normalized = _normalized_origin_country(source_value)
    if source_normalized and (
        existing_normalized is None
        or (_is_iso_origin_country(source_value) and str(existing_value or "").strip().upper() != existing_normalized)
    ):
        item.origin_country = source_normalized
        logger.info(
            "origin.normalized_origin_country country=%s source=origin_result",
            source_normalized,
        )
        if existing_value and existing_value != source_normalized:
            _append_origin_evidence(
                item,
                (
                    f"Origin country value replaced from {existing_value!r} "
                    f"with {source_normalized!r} after deterministic origin mapping."
                ),
            )
        return False
    if existing_normalized is not None:
        item.origin_country = existing_normalized
        logger.info(
            "origin.normalized_origin_country country=%s source=line",
            existing_normalized,
        )
        return False

    item.origin_country = None
    _append_missing(item, "source_country")
    _append_origin_evidence(
        item,
        "Origin country requires review because neither the line value nor origin result normalized to a country.",
    )
    return True


def _is_valid_origin_country(value: str | None) -> bool:
    """Return whether a value is a supported ISO country code or country name.

    Args:
        value: Candidate origin country text.

    Returns:
        True when the shared country normalizer resolves the value.
    """

    return _normalized_origin_country(value) is not None


def _normalized_origin_country(value: str | None) -> str | None:
    return normalize_country_code(value)


def _is_iso_origin_country(value: str | None) -> bool:
    text = (value or "").strip()
    return len(text) == 2 and text.upper() == text and normalize_country_code(text) == text


def _append_origin_evidence(item: ProcessedLineItem, note: str) -> None:
    if note and note not in item.origin_evidence:
        item.origin_evidence.append(note)


def _apply_synthesis_reasoning(
    items: list[ProcessedLineItem],
    synthesis: BatchDecisionSynthesis,
) -> None:
    summary_by_line = {summary.line_id: summary for summary in synthesis.line_summaries}
    for item in items:
        summary = summary_by_line.get(item.line_id or "")
        if summary is not None and summary.classification_reasoning:
            item.classification_reasoning = summary.classification_reasoning


def _has_blocking_reviewer_actions(
    item: ProcessedLineItem,
    *,
    workbench: DeclarationClassificationWorkbench | None,
    origin: DeclarationOriginPreferenceResult | None,
    valuation_line: DeclarationValuationLineWorksheet | None,
    taric: DeclarationTaricEnrichment | None,
    completeness_line: object | None,
) -> bool:
    if workbench is not None and any(action.blocking for action in workbench.review_actions):
        return True
    if origin is not None and (
        origin.blocking_reasons
        or any(action.blocking for action in origin.review_actions)
    ):
        return True
    if valuation_line is not None and any(action.blocking for action in valuation_line.review_actions):
        return True
    if taric is not None and any(action.blocking for action in taric.review_actions):
        return True
    if completeness_line is not None:
        fields = getattr(completeness_line, "fields", [])
        if any(bool(getattr(field, "blocking", False)) for field in fields):
            return True
    if item.filing_readiness is not None and item.filing_readiness.blockers:
        return True
    return item.manual_signoff_required and not item.manual_signoff_completed


def _valuation_line_map(
    valuation_worksheet: DeclarationValuationWorksheet | None,
) -> dict[str, DeclarationValuationLineWorksheet]:
    if valuation_worksheet is None:
        return {}
    return {line.line_id: line for line in valuation_worksheet.lines}


def _append_missing(item: ProcessedLineItem, key: str | None) -> None:
    if key and key not in item.missing_information:
        item.missing_information.append(key)


def _fact_text(fact: DeclarationFact | None) -> str | None:
    value = getattr(fact, "value", None)
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("raw_value") or value.get("raw_date") or value.get("parsed_date") or value
    text = str(value).strip()
    return text or None


def _display_incoterm(job: BatchJob) -> str | None:
    if job.document_bundle is None:
        return None
    facts = job.document_bundle.declaration_facts
    incoterm = _incoterm_code(_fact_text(facts.incoterms.incoterm))
    named_place = _fact_text(facts.incoterms.named_place) or _incoterm_named_place_from_text(
        _fact_text(facts.incoterms.incoterm)
    )
    if incoterm and named_place:
        return f"{incoterm} {named_place}"
    return incoterm or named_place


def _incoterm_code(value: str | None) -> str | None:
    if not value:
        return None
    token = value.strip().split()[0].upper()
    return token[:3] if len(token) >= 3 else token


def _incoterm_named_place_from_text(value: str | None) -> str | None:
    if not value:
        return None
    parts = value.strip().split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else None


def _decimal_from_text(value: object | None) -> Decimal | None:
    if value is None:
        return None
    text = str(value)
    match = re.search(r"\d[\d\s.,]*", text)
    if match is None:
        return None
    raw = match.group(0).replace(" ", "")
    if "," in raw and "." in raw:
        raw = raw.replace(",", "")
    elif "," in raw:
        raw = raw.replace(",", ".")
    try:
        return Decimal(raw)
    except (InvalidOperation, ValueError):
        return None


def _float_or_none(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def _digits(value: str) -> str:
    return "".join(character for character in value if character.isdigit())
