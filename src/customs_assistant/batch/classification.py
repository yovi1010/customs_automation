import asyncio
import logging
import re

from app.i18n import t
from customs_assistant.batch.models import (
    BatchJob,
    ConfidenceLevel,
    ItemStatus,
    ProcessedLineItem,
    SupportingContextSuppression,
    SupportingDocContext,
)
from customs_assistant.batch.origin import OriginBatchProcessor, build_ocr_fields_from_context
from customs_assistant.core.config import get_valuation_config
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.localization import localized_message, prompt_response_instruction
from customs_assistant.core.log_safety import log_safe_event
from customs_assistant.core.models import Item
from customs_assistant.core.session import CustomsAssistant
from customs_assistant.core.utils import retry_async

logger = logging.getLogger(__name__)

_ORIGIN_MISSING_INFORMATION_KEYS = {
    "partner_country",
    "proof_of_origin_available",
    "proof_of_origin_type",
    "direct_transport",
    "manufacturing_description",
    "bom_provided",
    "input_hs_codes",
    "exw_price",
    "annex_22_01_list_rule",
}

_CONTEXT_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-я0-9]+", re.UNICODE)
_VIN_RE = re.compile(r"\b[A-HJ-NPR-Z0-9]{11,17}\b", re.IGNORECASE)
_GENERIC_CONTEXT_TOKENS = {
    "and",
    "for",
    "from",
    "goods",
    "item",
    "items",
    "line",
    "product",
    "products",
    "the",
    "use",
    "used",
    "vehicle",
    "with",
}
_SHIPMENT_WIDE_PREFIXES = (
    "all goods",
    "all items",
    "all lines",
    "all products",
    "entire shipment",
    "shipment",
    "shipment-wide",
    "consignment",
)


def _context_tokens(value: str) -> set[str]:
    """Return specific matching tokens for line-scoping support facts.

    Args:
        value: Text to tokenize.

    Returns:
        Specific alphanumeric tokens suitable for approximate line matching.

    Raises:
        None.
    """

    tokens: set[str] = set()
    for token in _CONTEXT_TOKEN_RE.findall(value.casefold()):
        if token in _GENERIC_CONTEXT_TOKENS:
            continue
        if token.isdigit() and len(token) != 4:
            continue
        if len(token) < 3:
            continue
        tokens.add(token)
    return tokens


def _is_shipment_wide_context(value: str) -> bool:
    """Return whether a support fact explicitly applies to the whole shipment.

    Args:
        value: Supporting-context fact text.

    Returns:
        True when the text declares shipment-wide applicability.

    Raises:
        None.
    """

    lowered = value.strip().casefold()
    return lowered.startswith(_SHIPMENT_WIDE_PREFIXES) or "applies to all" in lowered


def _supporting_value_matches_item(value: str, description: str) -> bool:
    """Return whether a supporting fact should be exposed to one item prompt.

    Args:
        value: Supporting fact or product hint.
        description: Batch line item description.

    Returns:
        True when the fact is shipment-wide or specifically matches the line.

    Raises:
        None.
    """

    cleaned_value = value.strip()
    cleaned_description = description.strip()
    if not cleaned_value or not cleaned_description:
        return False

    value_folded = cleaned_value.casefold()
    description_folded = cleaned_description.casefold()
    if _is_shipment_wide_context(value_folded):
        return True
    if value_folded in description_folded or description_folded in value_folded:
        return True

    value_vins = {match.group(0).upper() for match in _VIN_RE.finditer(cleaned_value)}
    if value_vins:
        description_vins = {
            match.group(0).upper() for match in _VIN_RE.finditer(cleaned_description)
        }
        if value_vins & description_vins:
            return True

    value_tokens = _context_tokens(cleaned_value)
    description_tokens = _context_tokens(cleaned_description)
    if not value_tokens or not description_tokens:
        return False
    overlap = value_tokens & description_tokens
    required_overlap = 1 if len(value_tokens) == 1 else 2
    return len(overlap) >= required_overlap


def _record_suppressed_context(
    supporting_context: SupportingDocContext,
    *,
    field_name: str,
    value: str,
    reason: str,
    item: ProcessedLineItem,
) -> None:
    """Append one deduplicated support-context suppression audit entry.

    Args:
        supporting_context: Job-level supporting context to mutate.
        field_name: Field where the suppressed fact originated.
        value: Human-readable suppressed fact value.
        reason: Reviewer-facing suppression reason.
        item: Batch line item the fact was checked against.

    Returns:
        None.

    Raises:
        None.
    """

    entry = SupportingContextSuppression(
        field_name=field_name,
        value=value[:1000],
        reason=reason,
        line_number=item.line_number,
        line_description=item.description[:300] if item.description else None,
    )
    key = (
        entry.field_name,
        entry.value,
        entry.reason,
        entry.line_number,
        entry.line_description,
    )
    existing = {
        (
            current.field_name,
            current.value,
            current.reason,
            current.line_number,
            current.line_description,
        )
        for current in supporting_context.suppressed_context
    }
    if key not in existing:
        supporting_context.suppressed_context.append(entry)


def _scoped_supporting_context(
    supporting_context: SupportingDocContext | None,
    item: ProcessedLineItem,
) -> SupportingDocContext | None:
    """Return supporting context filtered to facts applicable to one line.

    Args:
        supporting_context: Job-level supporting document context.
        item: Batch line item receiving prompt context.

    Returns:
        A copy of the supporting context with line-scoped prompt fields filtered.

    Raises:
        None.
    """

    if supporting_context is None:
        return None

    scoped = supporting_context.model_copy(deep=True)
    scoped_material_specs: list[dict[str, str]] = []
    for spec in supporting_context.material_specs:
        product = str(spec.get("product") or "").strip()
        material = str(spec.get("material") or "").strip()
        match_text = product or material
        if match_text and _supporting_value_matches_item(match_text, item.description):
            scoped_material_specs.append(spec)
            continue
        _record_suppressed_context(
            supporting_context,
            field_name="material_specs",
            value=f"{product}: {material}".strip(": "),
            reason="material spec did not match this invoice line",
            item=item,
        )
    scoped.material_specs = scoped_material_specs

    scoped_technical_details: list[str] = []
    for detail in supporting_context.technical_details:
        if _supporting_value_matches_item(detail, item.description):
            scoped_technical_details.append(detail)
            continue
        _record_suppressed_context(
            supporting_context,
            field_name="technical_details",
            value=detail,
            reason="technical detail did not match this invoice line",
            item=item,
        )
    scoped.technical_details = scoped_technical_details

    scoped_intended_use_notes: list[str] = []
    for note in supporting_context.intended_use_notes:
        if _supporting_value_matches_item(note, item.description):
            scoped_intended_use_notes.append(note)
            continue
        _record_suppressed_context(
            supporting_context,
            field_name="intended_use_notes",
            value=note,
            reason="intended-use note did not match this invoice line",
            item=item,
        )
    scoped.intended_use_notes = scoped_intended_use_notes
    scoped.suppressed_context = list(supporting_context.suppressed_context)
    return scoped


async def generate_clarification_prompt_llm(
    item: ProcessedLineItem,
    language: str | None = None,
) -> str:
    """
    Generate targeted clarification questions using LLM based on the
    classification reasoning. Falls back to keyword-based if LLM fails.
    """
    reasoning = item.classification_reasoning or ""
    description = item.description or ""
    lang = language or "en"

    # Only call LLM if we have reasoning to work with
    if reasoning and len(reasoning) > 20:
        try:
            config = get_valuation_config()
            provider = get_llm_provider(config)
            language_instruction = prompt_response_instruction(lang)
            # Keep prompt short so the model has plenty of output token budget
            # Ask for exactly ONE question to avoid token limit truncation mid-sentence
            prompt = f"""Customs classification question generation:

Product: "{description[:200]}"
Key ambiguity: "{reasoning[:300]}"

Language instruction: {language_instruction}

Write exactly ONE short, specific clarification question (a complete sentence ending with '?') that would resolve the most critical ambiguity.
Return ONLY the question, nothing else."""

            response = await provider.generate(
                prompt=prompt,
                system=(
                    "Generate a specific customs clarification question as a complete sentence. "
                    f"{language_instruction}"
                ),
                temperature=0.2,
                max_tokens=500,
            )
            questions = response.strip()
            if questions and len(questions) > 5:
                return questions
        except Exception as e:
            log_safe_event(
                logger,
                logging.WARNING,
                "batch.classification_clarification_failed",
                error=e,
            )

    # Fallback: keyword-based (kept as safety net)
    return generate_clarification_prompt_keyword(item, lang)


def generate_clarification_prompt_keyword(
    item: ProcessedLineItem,
    language: str | None = None,
) -> str:
    """Keyword-based fallback for clarification prompt generation."""
    prompts = []
    lang = language or "en"

    if item.classification_confidence == ConfidenceLevel.LOW:
        desc_lower = (item.description or "").lower()

        if any(w in desc_lower for w in ["part", "component", "accessory"]):
            prompts.append(localized_message("batch.clarification.machine", lang))
        if any(w in desc_lower for w in ["plastic", "metal", "rubber", "wood", "textile"]):
            prompts.append(localized_message("batch.clarification.material_percent", lang))
        elif not any(w in desc_lower for w in ["steel", "iron", "aluminium", "copper", "leather", "cotton", "polyester"]):
            prompts.append(localized_message("batch.clarification.material", lang))

        if any(w in desc_lower for w in ["device", "machine", "equipment", "tool"]):
            prompts.append(localized_message("batch.clarification.function", lang))

        if not any(w in desc_lower for w in ["industrial", "commercial", "consumer", "household"]):
            prompts.append(localized_message("batch.clarification.use", lang))

    if item.origin_confidence == ConfidenceLevel.LOW:
        prompts.append(localized_message("batch.clarification.origin", lang))

    if not prompts:
        prompts.append(localized_message("batch.clarification.details", lang))

    return "; ".join(prompts[:3])


def generate_clarification_prompt(
    item: ProcessedLineItem,
    language: str | None = None,
) -> str:
    """Sync wrapper — kept for backward compatibility. Prefers LLM-based."""
    lang = language or "en"
    try:
        asyncio.get_running_loop()
        # Already in async context — can't await here, fall back to keyword-based
        return generate_clarification_prompt_keyword(item, lang)
    except RuntimeError:
        # No running loop — safe to run async
        return asyncio.run(generate_clarification_prompt_llm(item, lang))


class BatchClassifier:
    """Legacy ProcessedLineItem classifier for simple batch inputs.

    classify_item remains available for uploads without a DocumentBundle and
    for reclassification compatibility. Document-pack decisions must use the
    declaration pipeline so normalized declaration facts, not scoped supporting
    text, are the classification evidence source.
    """

    def __init__(self, assistant: CustomsAssistant | None = None):
        self._assistant = assistant

    @property
    def assistant(self) -> CustomsAssistant:
        """Return the shared customs assistant, constructing it only when needed.

        Returns:
            Shared assistant used by legacy batch classification.
        """

        if self._assistant is None:
            self._assistant = CustomsAssistant()
        return self._assistant

    @assistant.setter
    def assistant(self, value: CustomsAssistant) -> None:
        """Set the shared customs assistant used by legacy batch classification.

        Args:
            value: Assistant instance to reuse for legacy classification calls.

        Returns:
            None.
        """

        self._assistant = value

    def _get_origin_processor(self) -> OriginBatchProcessor:
        """Create an OriginBatchProcessor using the shared origin service."""
        return OriginBatchProcessor()

    def _get_required_documents(self, preference_eligible: bool, agreement: str) -> list[str]:
        """
        Return list of required documents based on origin/preference.
        This is critical for customs compliance - agents need to know what paperwork is required.
        """
        docs = []

        if not preference_eligible:
            # No preference - standard documentation
            docs.append("Commercial Invoice")
            docs.append("Packing List")
            return docs

        # Preference claimed - need proof of origin
        docs.append("Commercial Invoice")
        docs.append("Packing List")

        # Map agreement to specific document requirements
        agreement_lower = (agreement or "").lower()

        if "pem" in agreement_lower or "pan-euro-med" in agreement_lower:
            docs.append("EUR-MED Movement Certificate or Origin Declaration")
            docs.append("Supplier's Declaration (if not manufacturer)")
        elif "gsp" in agreement_lower:
            docs.append("Form A (GSP Certificate of Origin)")
            docs.append("Registered Exporter Statement (REX) if applicable")
        elif any(x in agreement_lower for x in ["ceta", "canada"]):
            docs.append("Origin Declaration on Invoice")
        elif any(x in agreement_lower for x in ["epa", "acp"]):
            docs.append("EUR.1 Movement Certificate")
        elif any(x in agreement_lower for x in ["uk", "tca"]):
            docs.append("Statement on Origin")
        else:
            # Generic EU FTA requirements
            docs.append("EUR.1 Movement Certificate or Origin Declaration")
            docs.append("Long-Term Supplier's Declaration (LTSD) if applicable")

        docs.append("Transport Documents (Bill of Lading / AWB / CMR)")

        return docs

    @staticmethod
    def _reset_origin_outputs(item: ProcessedLineItem) -> None:
        """Clear stale origin determination outputs while preserving origin country."""

        item.preference_eligible = None
        item.preference_agreement = None
        item.origin_rule = None
        item.origin_reasoning = None
        item.required_documents = []
        item.origin_confidence = None
        item.origin_flow_status = None
        item.requires_proof_review = False
        item.origin_review_required = False
        item.origin_evidence = []
        item.origin_citations = []
        item.origin_decision_id = None
        item.origin_model_provider = None
        item.origin_model_id = None
        item.origin_prompt_sha = None
        item.origin_taric_version = None
        item.origin_agreement_version = None
        item.origin_decided_at = None
        item.origin_correlation_id = None
        item.missing_information = [
            key for key in item.missing_information if key not in _ORIGIN_MISSING_INFORMATION_KEYS
        ]

    @staticmethod
    def _mark_origin_depends_on_provisional_classification(item: ProcessedLineItem) -> None:
        """Surface that origin was calculated from a low-confidence HS-6 code."""

        note = (
            "Origin determination depends on a low-confidence provisional HS-6 "
            "classification; classification reviewer confirmation is required."
        )
        if note not in item.origin_evidence:
            item.origin_evidence.append(note)
        item.origin_review_required = True
        item.status = ItemStatus.REQUIRES_INPUT
        if item.origin_confidence == ConfidenceLevel.HIGH:
            item.origin_confidence = ConfidenceLevel.MEDIUM
        if item.origin_reasoning and note not in item.origin_reasoning:
            item.origin_reasoning = f"{item.origin_reasoning} {note}"
        elif not item.origin_reasoning:
            item.origin_reasoning = note

    async def refresh_origin_for_item(
        self,
        item: ProcessedLineItem,
        job: BatchJob,
        language: str | None = None,
    ) -> ProcessedLineItem:
        """Re-run batch origin determination for an existing reviewed item.

        Args:
            item: Batch line item with current reviewer facts.
            job: Owning batch job.
            language: Optional response language code.

        Returns:
            Updated line item with fresh origin fields.

        Raises:
            None.
        """

        lang = language or job.language or "en"
        self._reset_origin_outputs(item)
        hs_code = item.taric_code[:6] if item.taric_code else ""
        if not hs_code:
            item.origin_confidence = ConfidenceLevel.LOW
            item.origin_reasoning = localized_message("origin.no_hs_fallback", lang)
            item.origin_flow_status = "review_required"
            item.origin_review_required = True
            item.status = ItemStatus.REQUIRES_INPUT
            return item

        try:
            item = await self._process_origin_batch(item, job, hs_code, lang)
        except Exception as exc:
            log_safe_event(
                logger,
                logging.ERROR,
                "batch.origin_refresh_failed",
                error=exc,
                metrics={"line_number": item.line_number},
            )
            item.origin_confidence = ConfidenceLevel.LOW
            item.origin_reasoning = localized_message(
                "origin.batch_failure",
                lang,
                error=str(exc),
            )
            item.origin_flow_status = "error"
            item.preference_eligible = None
            item.origin_review_required = True
            item.status = ItemStatus.REQUIRES_INPUT

        if item.classification_confidence == ConfidenceLevel.LOW:
            self._mark_origin_depends_on_provisional_classification(item)

        item.required_documents = self._get_required_documents(
            item.preference_eligible or False,
            item.preference_agreement or "",
        )
        return item

    @staticmethod
    def _material_from_context(item_context_parts: list[str]) -> str | None:
        """Return clean material text from labelled item context."""

        for part in item_context_parts:
            if part.startswith("Material:"):
                material = part.removeprefix("Material:").strip()
                return material or None
        return None

    async def classify_item(self, item: ProcessedLineItem, job: BatchJob | None = None, language: str | None = None) -> ProcessedLineItem:
        """Process classification and origin for a legacy single line item.

        This compatibility path is for simple non-document-bundle inputs and
        manual reclassification only. DocumentBundle packs must use
        BatchDecisionPipeline so classification evidence comes from normalized
        declaration facts, not ProcessedLineItem supporting context.
        """
        lang = language or (job.language if job else "en")
        sup = _scoped_supporting_context(job.supporting_context, item) if job else None

        # AUDIT-008: Check if ECJ should be searched
        include_ecj = job.include_ecj_rulings if job else True

        item_context_parts = []
        if sup:
            for spec in (sup.material_specs or []):
                prod = (spec.get("product") or "").lower()
                desc_lower = (item.description or "").lower()
                if prod and (prod in desc_lower or desc_lower in prod):
                    material = str(spec.get("material") or "").strip()
                    if material:
                        item_context_parts.append(f"Material: {material}")
            for note in (sup.intended_use_notes or []):
                item_context_parts.append(f"Intended use: {note}")
            for detail in (sup.technical_details or []):
                item_context_parts.append(f"Technical: {detail}")
        item_context_str = "; ".join(item_context_parts) if item_context_parts else None

        classification_item = Item(
            description=item.description,
            material=item.material_info or self._material_from_context(item_context_parts),
            intended_use=item.intended_use_info,
            language=lang,
            additional_context=item_context_str,
        )

        logger.debug(f"Item {item.line_number} -> Classification input: "
                    f"desc='{classification_item.description[:100]}', "
                    f"material='{classification_item.material}', "
                    f"intended_use='{classification_item.intended_use}', "
                    f"additional_context='{(classification_item.additional_context or '')[:200]}'")

        cl_result = await retry_async(
            self.assistant.classifier.classify,
            classification_item
        )
        item.taric_code = cl_result.taric_code
        item.taric_description = cl_result.description
        item.classification_reasoning = cl_result.reasoning
        item.confidence_reasoning = cl_result.confidence_reasoning
        item.missing_classification_attributes = list(
            cl_result.missing_classification_attributes
        )
        item.classification_confidence = cl_result.confidence
        item.legal_notes = cl_result.legal_notes_used
        item.alternatives = cl_result.alternatives
        item.additional_codes = cl_result.additional_codes
        item.classification_decision_id = cl_result.decision_id
        item.classification_model_provider = cl_result.model_provider
        item.classification_model_id = cl_result.model_id
        item.classification_prompt_sha = cl_result.prompt_sha
        item.classification_context_sha = cl_result.context_sha or None
        item.classification_taric_version = cl_result.taric_version
        item.classification_decided_at = cl_result.decided_at
        item.classification_correlation_id = cl_result.correlation_id
        item.classification_semantic_bti_tier = self._semantic_bti_tier_for_batch(
            cl_result.pre_classification_evidence
        )
        item.classification_semantic_bti_confirmed = False
        if include_ecj:
            item.ecj_rulings = cl_result.ecj_rulings

        # Surface clarification question to the user when we only have a best-guess
        if cl_result.needs_clarification and cl_result.clarification_question:
            extra = cl_result.clarification_question
            item.clarification_needed = (
                (item.clarification_needed + "; " if item.clarification_needed else "") + extra
            )

        logger.debug(f"Item {item.line_number} <- Classification result: "
                    f"code={cl_result.taric_code}, confidence={cl_result.confidence}, "
                    f"confidence_reasoning='{(cl_result.confidence_reasoning or '')[:200]}', "
                    f"alternatives={[a.code for a in cl_result.alternatives]}")

        # hs_code for origin: use best-guess if available, else empty (handled below)
        hs_code = item.taric_code[:6] if item.taric_code else ""

        if job and not job.check_origin:
            logger.info(f"Item {item.line_number}: Origin check skipped by user")
            item.origin_confidence = ConfidenceLevel.LOW
            item.origin_reasoning = t("origin.skipped", lang=lang)
        elif not hs_code:
            # No HS code available at all (classification failed entirely) — skip origin
            logger.warning(
                f"Item {item.line_number}: No HS code available for origin check — skipped"
            )
            item.origin_confidence = ConfidenceLevel.LOW
            item.origin_reasoning = localized_message("origin.no_hs_fallback", lang)
        else:
            # Default trade_direction to "import" if not set
            if job is None:
                logger.warning(
                    f"Item {item.line_number}: No BatchJob provided, using default trade_direction='import'"
                )
                job = BatchJob(job_id="", trade_direction="import")
            elif not job.trade_direction:
                logger.warning(
                    f"Item {item.line_number}: trade_direction not set, defaulting to 'import'"
                )
                job.trade_direction = "import"
            item = await self._process_origin_batch(item, job, hs_code, lang)
            if item.classification_confidence == ConfidenceLevel.LOW:
                self._mark_origin_depends_on_provisional_classification(item)

        item.required_documents = self._get_required_documents(
            item.preference_eligible or False,
            item.preference_agreement or ""
        )

        return item

    @staticmethod
    def _semantic_bti_tier_for_batch(evidence_items: list[object]) -> str | None:
        """Return the strongest semantic BTI tier from classification evidence.

        Args:
            evidence_items: Pre-classification evidence records from classifier output.

        Returns:
            ``strong_semantic``, ``warning_semantic``, or ``None``.

        Raises:
            None.
        """

        tiers: set[str] = set()
        for evidence in evidence_items:
            if getattr(evidence, "source_type", None) != "bti":
                continue
            tier = getattr(evidence, "evidence_tier", None)
            metadata = getattr(evidence, "retrieval_metadata", {}) or {}
            if tier not in {"strong_semantic", "warning_semantic"}:
                tier = metadata.get("semantic_evidence_tier") or metadata.get("evidence_tier")
            if str(tier) in {"strong_semantic", "warning_semantic"}:
                tiers.add(str(tier))
        if "strong_semantic" in tiers:
            return "strong_semantic"
        if "warning_semantic" in tiers:
            return "warning_semantic"
        return None

    async def _process_origin_batch(
        self,
        item: ProcessedLineItem,
        job: BatchJob,
        hs_code: str,
        lang: str,
    ) -> ProcessedLineItem:
        """Process origin using the ORIG-013 document-driven batch flow.

        Builds OcrDocumentFields from the job's supporting context and
        item data, then runs through the OriginBatchProcessor auto-resolve
        loop. Maps the resulting OriginFlowResult back to ProcessedLineItem
        fields.
        """
        processor = self._get_origin_processor()

        # Build OCR fields from existing batch context
        sup = _scoped_supporting_context(job.supporting_context, item)
        sup_dict = sup.model_dump() if sup else None

        ocr_fields = build_ocr_fields_from_context(
            origin_country=item.origin_country,
            invoice_header=None,  # Not directly available per-item
            supporting_context=sup_dict,
            description=item.description,
            hs_code=hs_code,
            incoterm=item.incoterm,
            invoice_value=item.invoice_value,
        )
        if job.trade_direction == "export" and job.target_market:
            ocr_fields.country_of_dispatch = job.target_market
        if job.manufacturing_location:
            location_note = f"Manufacturing location: {job.manufacturing_location}"
            ocr_fields.manufacturing_notes = (
                f"{ocr_fields.manufacturing_notes}; {location_note}"
                if ocr_fields.manufacturing_notes
                else location_note
            )

        # Determine agreement slug from job config
        agreement_slug = job.trade_agreement or None

        logger.debug(
            f"Item {item.line_number} -> Batch origin: "
            f"trade_direction={job.trade_direction}, hs_code={hs_code}, "
            f"partner_country={ocr_fields.claimed_origin_country or ocr_fields.manufacturer_country or ''}, "
            f"proof_type={ocr_fields.proof_type_detected}"
        )

        try:
            batch_result = await processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction=job.trade_direction,
                hs_code=hs_code,
                agreement_slug=agreement_slug,
                language=lang,
            )
        except Exception as e:
            log_safe_event(
                logger,
                logging.ERROR,
                "batch.origin_processing_failed",
                error=e,
                metrics={"line_number": item.line_number},
            )
            item.origin_confidence = ConfidenceLevel.LOW
            item.origin_reasoning = localized_message(
                "origin.batch_failure",
                lang,
                error=str(e),
            )
            item.origin_flow_status = "error"
            return item

        flow_result = batch_result.flow_result

        # Map OriginFlowResult to ProcessedLineItem fields
        item.origin_flow_status = flow_result.status
        item.origin_country = item.origin_country or (
            ocr_fields.claimed_origin_country
            or ocr_fields.manufacturer_country
            or ""
        )
        for missing_field in batch_result.missing_information:
            if missing_field not in item.missing_information:
                item.missing_information.append(missing_field)
        item.origin_evidence = ocr_fields.evidence
        item.origin_citations = ocr_fields.citations
        if ocr_fields.direct_transport_evidence:
            for evidence in ocr_fields.direct_transport_evidence:
                direct_transport_note = f"Direct transport hint: {evidence}"
                if direct_transport_note not in item.origin_evidence:
                    item.origin_evidence.append(direct_transport_note)

        # Map canonical service eligibility to batch fields.
        if flow_result.preference_eligible is True:
            item.preference_eligible = True
            item.origin_confidence = ConfidenceLevel.HIGH
        elif flow_result.preference_eligible is False:
            item.preference_eligible = False
            item.origin_confidence = ConfidenceLevel.HIGH
        elif flow_result.status == "conditions_not_met":
            item.preference_eligible = False
            item.origin_confidence = ConfidenceLevel.MEDIUM
        elif flow_result.finality in {"requires_input", "requires_review", "blocked"} or batch_result.missing_information:
            item.preference_eligible = None  # Cannot determine yet
            item.origin_confidence = (
                ConfidenceLevel.MEDIUM
                if (
                    flow_result.finality == "requires_review"
                    or (
                        flow_result.non_preferential_result is not None
                        and flow_result.non_preferential_result.manual_review_required
                    )
                )
                else ConfidenceLevel.LOW
            )
            item.origin_flow_status = "review_required"
            item.origin_review_required = True
            item.status = ItemStatus.REQUIRES_INPUT
            missing_origin_information = list(dict.fromkeys([
                *batch_result.missing_information,
                *flow_result.required_evidence,
                *flow_result.blocking_reasons,
            ]))
            if missing_origin_information:
                item.clarification_needed = (
                    (item.clarification_needed + "; " if item.clarification_needed else "")
                    + f"Missing origin data: {', '.join(missing_origin_information)}"
                )
        else:
            # Intermediate statuses (proof_required, consult_offered, conditions_met_need_proof)
            item.preference_eligible = None
            item.origin_confidence = ConfidenceLevel.MEDIUM

        # Map agreement name
        if flow_result.agreement:
            item.preference_agreement = flow_result.agreement

        # Map explanation
        item.origin_reasoning = flow_result.explanation

        if flow_result.origin_result:
            origin_result = flow_result.origin_result
            item.origin_decision_id = origin_result.decision_id
            item.origin_model_provider = origin_result.model_provider
            item.origin_model_id = origin_result.model_id
            item.origin_prompt_sha = origin_result.prompt_sha
            item.origin_taric_version = origin_result.taric_version
            item.origin_agreement_version = origin_result.agreement_version
            item.origin_decided_at = origin_result.decided_at
            item.origin_correlation_id = origin_result.correlation_id
            item.preference_eligible = origin_result.preference_eligible

        # Map origin_result details if available
        if flow_result.origin_result:
            item.origin_rule = ", ".join(flow_result.origin_result.conditions) if flow_result.origin_result.conditions else None
            if flow_result.origin_result.confidence:
                item.origin_confidence = flow_result.origin_result.confidence

        if flow_result.non_preferential_result:
            non_pref_result = flow_result.non_preferential_result
            if (
                non_pref_result.annex_22_01_warning
                and non_pref_result.annex_22_01_warning not in item.origin_evidence
            ):
                item.origin_evidence.append(non_pref_result.annex_22_01_warning)
            if (
                non_pref_result.certificate_warning
                and non_pref_result.certificate_warning not in item.origin_evidence
            ):
                item.origin_evidence.append(non_pref_result.certificate_warning)
            if non_pref_result.manual_review_required:
                item.origin_review_required = True
                item.status = ItemStatus.REQUIRES_INPUT
                if "annex_22_01_list_rule" not in item.missing_information:
                    item.missing_information.append("annex_22_01_list_rule")
                if item.origin_confidence == ConfidenceLevel.HIGH:
                    item.origin_confidence = ConfidenceLevel.MEDIUM
                annex_note = "Annex 22-01 list-rule review required"
                item.clarification_needed = (
                    (item.clarification_needed + "; " if item.clarification_needed else "")
                    + annex_note
                    if annex_note not in (item.clarification_needed or "")
                    else item.clarification_needed
                )

        # Map OCR proof uncertainty flag
        item.requires_proof_review = batch_result.proof_ocr_uncertainty

        logger.debug(
            f"Item {item.line_number} <- Batch origin result: "
            f"status={flow_result.status}, "
            f"preferential={item.preference_eligible}, "
            f"agreement={flow_result.agreement}, "
            f"auto_resolved={batch_result.auto_resolved}, "
            f"iterations={batch_result.iterations}, "
            f"missing={batch_result.missing_information}"
        )

        return item
