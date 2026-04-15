import asyncio
import logging
from typing import List, Optional

from customs_assistant.batch.models import ProcessedLineItem, BatchJob, ConfidenceLevel
from customs_assistant.batch.origin import OriginBatchProcessor, OcrDocumentFields, build_ocr_fields_from_context
from customs_assistant.core.models import Item
from customs_assistant.core.session import CustomsAssistant
from customs_assistant.core.llm_providers import get_llm_provider
from customs_assistant.core.config import get_valuation_config
from customs_assistant.core.utils import retry_async
from customs_assistant.origin.engine import OriginEngine
from app.i18n import t

logger = logging.getLogger(__name__)


async def generate_clarification_prompt_llm(item: ProcessedLineItem) -> str:
    """
    Generate targeted clarification questions using LLM based on the
    classification reasoning. Falls back to keyword-based if LLM fails.
    """
    reasoning = item.classification_reasoning or ""
    description = item.description or ""

    # Only call LLM if we have reasoning to work with
    if reasoning and len(reasoning) > 20:
        try:
            config = get_valuation_config()
            provider = get_llm_provider(config)
            # Keep prompt short so the model has plenty of output token budget
            # Ask for exactly ONE question to avoid token limit truncation mid-sentence
            prompt = f"""Customs classification question generation:

Product: "{description[:200]}"
Key ambiguity: "{reasoning[:300]}"

Write exactly ONE short, specific clarification question (a complete sentence ending with '?') that would resolve the most critical ambiguity.
Return ONLY the question, nothing else."""

            response = await provider.generate(
                prompt=prompt,
                system="Generate a specific customs clarification question as a complete sentence.",
                temperature=0.2,
                max_tokens=500,
            )
            questions = response.strip()
            if questions and len(questions) > 5:
                return questions
        except Exception as e:
            logger.warning(f"LLM clarification generation failed, falling back to keyword-based: {e}")

    # Fallback: keyword-based (kept as safety net)
    return generate_clarification_prompt_keyword(item)


def generate_clarification_prompt_keyword(item: ProcessedLineItem) -> str:
    """Keyword-based fallback for clarification prompt generation."""
    prompts = []

    if item.classification_confidence == ConfidenceLevel.LOW:
        desc_lower = (item.description or "").lower()

        if any(w in desc_lower for w in ["part", "component", "accessory"]):
            prompts.append("Specify the machine/device this is intended for")
        if any(w in desc_lower for w in ["plastic", "metal", "rubber", "wood", "textile"]):
            prompts.append("Confirm primary material composition (%)")
        elif not any(w in desc_lower for w in ["steel", "iron", "aluminium", "copper", "leather", "cotton", "polyester"]):
            prompts.append("Specify material composition")

        if any(w in desc_lower for w in ["device", "machine", "equipment", "tool"]):
            prompts.append("Clarify primary function/purpose")

        if not any(w in desc_lower for w in ["industrial", "commercial", "consumer", "household"]):
            prompts.append("Industrial or consumer use?")

    if item.origin_confidence == ConfidenceLevel.LOW:
        prompts.append("Confirm country of origin with documentation")

    if not prompts:
        prompts.append("Provide more detailed product specifications")

    return "; ".join(prompts[:3])


def generate_clarification_prompt(item: ProcessedLineItem) -> str:
    """Sync wrapper — kept for backward compatibility. Prefers LLM-based."""
    try:
        loop = asyncio.get_running_loop()
        # Already in async context — can't await here, fall back to keyword-based
        return generate_clarification_prompt_keyword(item)
    except RuntimeError:
        # No running loop — safe to run async
        return asyncio.run(generate_clarification_prompt_llm(item))


class BatchClassifier:
    """Handles classification and origin determination for batch processing."""

    def __init__(self, assistant: Optional[CustomsAssistant] = None):
        self.assistant = assistant or CustomsAssistant()

    def _get_origin_processor(self) -> OriginBatchProcessor:
        """Create an OriginBatchProcessor with a fresh OriginEngine."""
        from customs_assistant.core.config import get_origin_config
        origin_config = get_origin_config()
        engine = OriginEngine(
            db_path=origin_config.db_path,
            chroma_path=origin_config.chroma_path,
        )
        return OriginBatchProcessor(engine)

    def _get_required_documents(self, preference_eligible: bool, agreement: str) -> List[str]:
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

    async def classify_item(self, item: ProcessedLineItem, job: Optional[BatchJob] = None, language: Optional[str] = None) -> ProcessedLineItem:
        """Process classification and origin for a single item."""
        lang = language or (job.language if job else "en")
        sup = job.supporting_context if job else None
        
        item_context_parts = []
        if sup:
            for spec in (sup.material_specs or []):
                prod = (spec.get("product") or "").lower()
                desc_lower = (item.description or "").lower()
                if prod in desc_lower or desc_lower in prod or len(sup.material_specs) == 1:
                    item_context_parts.append(f"Material: {spec.get('material', '')}")
            for note in (sup.intended_use_notes or []):
                item_context_parts.append(f"Intended use: {note}")
            for detail in (sup.technical_details or []):
                item_context_parts.append(f"Technical: {detail}")
        item_context_str = "; ".join(item_context_parts) if item_context_parts else None

        classification_item = Item(
            description=item.description,
            material=item.material_info or (item_context_parts[0] if item_context_parts and item_context_parts[0].startswith("Material:") else None),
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
        item.classification_confidence = cl_result.confidence
        item.legal_notes = cl_result.legal_notes_used
        item.alternatives = cl_result.alternatives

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
            item.origin_reasoning = "Origin could not be determined: HS code classification failed. Please provide more details and reclassify."
        elif job and job.trade_direction:
            # ORIG-013: Use the new document-driven batch flow when trade_direction is set
            item = await self._process_origin_batch(item, job, hs_code, lang)
        else:
            if not item.origin_country:
                item.origin_country = "UNKNOWN"
                item.origin_confidence = ConfidenceLevel.LOW
                item.clarification_needed = (item.clarification_needed or "") + "; Origin country not found in invoice - must be provided for accurate duty calculation"
                logger.warning(f"Item {item.line_number}: Origin country not extracted, flagged for review")

            target = (job.target_market if job else None) or "EU"
            agreement = (job.trade_agreement if job else None) or "auto-detect"
            manufacturing = (job.manufacturing_location if job else None) or "unknown"

            origin_q = t("origin.query_template", lang=lang).format(
                origin=item.origin_country,
                target=target,
                agreement=agreement,
                manufacturing=manufacturing
            )

            if sup:
                origin_extras = []
                for cert in (sup.origin_certificates or []):
                    origin_extras.append(f"Origin certificate found: {cert.get('cert_type', '?')} for country {cert.get('country', '?')}: {cert.get('details', '')}")
                for decl in (sup.supplier_declarations or []):
                    origin_extras.append(f"Supplier declaration: {decl}")
                if sup.shipping_route:
                    origin_extras.append(f"Shipping route: {sup.shipping_route}")
                if origin_extras:
                    origin_q += "\n\nEvidence from supporting documents:\n" + "\n".join(origin_extras)

            logger.debug(f"Item {item.line_number} -> Origin input: "
                        f"hs_code={hs_code}, origin_country={item.origin_country}, "
                        f"target={target}, agreement={agreement}, "
                        f"query_length={len(origin_q)}, "
                        f"has_doc_evidence={'Evidence from supporting' in origin_q}")
            logger.debug(f"Item {item.line_number} -> Origin query: {origin_q[:300]}")

            origin_result = await retry_async(
                self.assistant.determine_origin,
                hs_code,
                origin_q,
                language=lang
            )
            item.preference_eligible = origin_result.qualifies_preferential
            item.preference_agreement = origin_result.agreement
            item.origin_reasoning = origin_result.explanation
            item.origin_confidence = origin_result.confidence
            
            logger.debug(f"Item {item.line_number} <- Origin result: "
                        f"preferential={origin_result.qualifies_preferential}, "
                        f"agreement={origin_result.agreement}, "
                        f"confidence={origin_result.confidence}, "
                        f"explanation='{origin_result.explanation[:200]}'")

        item.required_documents = self._get_required_documents(
            item.preference_eligible or False,
            item.preference_agreement or ""
        )

        return item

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
        sup = job.supporting_context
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

        # Determine agreement slug from job config
        agreement_slug = job.trade_agreement or None

        logger.debug(
            f"Item {item.line_number} -> Batch origin: "
            f"trade_direction={job.trade_direction}, hs_code={hs_code}, "
            f"partner_country={ocr_fields.country_of_dispatch or ocr_fields.seller_country}, "
            f"proof_type={ocr_fields.proof_type_detected}"
        )

        try:
            batch_result = await processor.process_item(
                ocr_fields=ocr_fields,
                trade_direction=job.trade_direction,
                hs_code=hs_code,
                agreement_slug=agreement_slug,
            )
        except Exception as e:
            logger.error(f"Item {item.line_number}: Origin batch processing failed: {e}")
            item.origin_confidence = ConfidenceLevel.LOW
            item.origin_reasoning = f"Origin determination failed: {e}"
            item.origin_flow_status = "error"
            return item

        flow_result = batch_result.flow_result

        # Map OriginFlowResult to ProcessedLineItem fields
        item.origin_flow_status = flow_result.status
        item.origin_country = item.origin_country or (
            ocr_fields.country_of_dispatch or ocr_fields.seller_country or ""
        )
        item.missing_information = batch_result.missing_information

        # Map status to preference eligibility
        if flow_result.status == "preferential":
            item.preference_eligible = True
            item.origin_confidence = ConfidenceLevel.HIGH
        elif flow_result.status == "non_preferential":
            item.preference_eligible = False
            item.origin_confidence = ConfidenceLevel.HIGH
        elif flow_result.status == "no_agreement":
            item.preference_eligible = False
            item.origin_confidence = ConfidenceLevel.HIGH
        elif flow_result.status == "conditions_not_met":
            item.preference_eligible = False
            item.origin_confidence = ConfidenceLevel.MEDIUM
        elif flow_result.status == "requires_more_info":
            item.preference_eligible = None  # Cannot determine yet
            item.origin_confidence = ConfidenceLevel.LOW
            if batch_result.missing_information:
                item.clarification_needed = (
                    (item.clarification_needed + "; " if item.clarification_needed else "")
                    + f"Missing origin data: {', '.join(batch_result.missing_information)}"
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

        # Map origin_result details if available
        if flow_result.origin_result:
            item.origin_rule = ", ".join(flow_result.origin_result.conditions) if flow_result.origin_result.conditions else None
            if flow_result.origin_result.confidence:
                item.origin_confidence = flow_result.origin_result.confidence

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
