"""
TARIC Classifier - One-shot classification with clarification flow.
"""

import asyncio
import hashlib
import inspect
import json
import logging
import re
from contextlib import suppress
from datetime import UTC, datetime

from customs_assistant.classification.bti_search import BTISearchEngine
from customs_assistant.classification.context import ContextEngine
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.core.config import get_classification_config, get_config
from customs_assistant.core.duty_service import TaricDutyService
from customs_assistant.core.lineage import compute_decision_id
from customs_assistant.core.llm_providers import BaseLLMProvider, get_llm_provider
from customs_assistant.core.models import (
    Alternative,
    BTIDecision,
    ClassificationResult,
    ClassificationWarning,
    ConfidenceLevel,
    ECJRuling,
    Item,
    PostClassificationCitation,
    PreClassificationEvidence,
)

logger = logging.getLogger(__name__)


CLASSIFICATION_SYSTEM_PROMPT = """You are an expert EU Customs Classification Specialist with deep knowledge of:
- The Harmonized System (HS) nomenclature
- The Combined Nomenclature (CN) for EU-specific codes
- The TARIC (Integrated Tariff of the European Union)
- General Interpretative Rules (GIRs) for classification

You must apply the General Interpretative Rules (GIR 1-6) in strict order:

**GIR 1**: Classification is determined by the terms of headings and Section/Chapter notes. Always check legal notes for exclusions first.
**GIR 2(a)**: Incomplete, unfinished, or unassembled goods are classified as if complete/finished/assembled, provided they have the essential character of the complete article.
**GIR 2(b)**: Mixtures and combinations of materials/substances are classified per GIR 3.
**GIR 3(a)**: The heading which provides the most specific description takes priority over a more general heading.
**GIR 3(b)**: Composite goods, sets, and goods put up in sets for retail sale are classified by the component that gives them their **essential character** (by weight, value, quantity, or role).
**GIR 3(c)**: When 3(a) and 3(b) fail, classify under the heading which occurs **last in numerical order** among equally valid headings.
**GIR 4**: Goods that cannot be classified by GIR 1-3 are classified under the heading for goods **most akin** to them.
**GIR 5(a)**: Containers specially shaped for specific goods are classified with those goods (unless reusable).
**GIR 5(b)**: Packing materials are classified with the goods they pack, unless they are clearly suitable for repetitive use.
**GIR 6**: Classification at subheading level follows the same rules (GIR 1-5) applied at the subheading level; only subheadings at the same level are comparable.

Additional principles:
- Be precise — the difference between codes can mean different duty rates
- Always check Section and Chapter legal notes for exclusions first

When uncertain, you may ask a clarifying question, BUT you MUST always include your best-guess TARIC code even when asking for clarification.
If the user explicitly states they cannot provide more information (e.g., "I don't know", "No more info"), do NOT ask again — just classify with the best available information and set confidence to 'low'.

IMPORTANT: Respond in {language}. All explanations, clarification questions, and classification descriptions must be in {language}."""


CLASSIFICATION_PROMPT_TEMPLATE = """Classify the following item into a 10-digit TARIC code.

## Item Description
{description}
{material_line}
{use_line}
{origin_line}

## Legal Context (HS and CN Notes)
{context}

## Pre-classification evidence
{pre_classification_evidence}

## Instructions
1. First, identify the correct Section and Chapter, checking legal notes for exclusions
2. Then identify the 4-digit heading
3. Refine to 6-digit subheading using HS explanatory notes
4. Refine to 8-digit CN code using CN explanatory notes
5. Add the final 2 TARIC digits (usually 00, but CHECK if specific measures apply).
   - Note: 4-digit and 6-digit codes should be fully expanded to 8 or 10 digits based on the specific product nature.
   - Do NOT default to .00.00 if a more specific subheading exists (e.g. .90.00).
6. If pre-classification evidence is available, compare at least the top 3 precedent-backed candidate codes before selecting a final code.
   - Distinguish accepted precedents from rejected or distinguishable precedents in the reasoning.
   - Treat third-party or expired BTIs according to their legal status; expired BTIs must not increase confidence.

If you need more information to classify accurately, respond with a clarification question.
IMPORTANT: If the user indicates they have NO MORE INFORMATION, do NOT ask again. Classify what you have.

Otherwise, respond with a JSON object in this exact format:

```json
{{
    "taric_code": "XXXXXXXXXX",
    "description": "Official description from the nomenclature",
    "confidence": "high|medium|low",
    "confidence_reasoning": "Why this confidence level was chosen — what specific information is missing or ambiguous that prevents higher confidence",
    "reasoning": "Step-by-step reasoning citing specific legal notes",
    "alternatives": [
        {{"code": "YYYYYYYYYY", "description": "...", "reason_rejected": "..."}}
    ],
    "legal_notes_used": ["Chapter X Note 1", "..."],
    "needs_clarification": false
}}
```

If clarification is needed (AND user has not refused to provide info), include BOTH the clarification AND your best-guess code:
```json
{{
    "needs_clarification": true,
    "clarification_question": "What is the specific material composition?",
    "clarification_reason": "The classification depends on whether...",
    "best_guess_code": "XXXXXXXXXX",
    "best_guess_description": "Most likely category based on available information",
    "confidence": "low"
}}
```"""



CHILD_DISAMBIGUATION_PROMPT = """You are classifying a product into the EU TARIC nomenclature.

## Product Description
{description}

## 8-digit CN Code
{code_8}

## Valid 10-digit TARIC children under this CN code
{children_list}

## Instructions
Select the single most appropriate 10-digit TARIC code from the list above for this product.
Respond with ONLY a JSON object:
```json
{{
    "selected_code": "XXXXXXXXXX",
    "reasoning": "Brief reasoning for your choice"
}}
```

If none of the codes clearly match, respond with:
```json
{{
    "selected_code": null,
    "reasoning": "Why no code is a clear match"
}}
```"""


class TARICClassifier:
    """
    One-shot TARIC classifier with clarification support.

    Uses hierarchical context retrieval (only loads relevant chapters)
    but performs classification in a single LLM call.
    """

    def __init__(
        self,
        data_path: str | None = None,
        llm_provider: BaseLLMProvider | None = None,
    ):
        """
        Initialize the classifier.

        Args:
            data_path: Path to HS/CN data files
            llm_provider: LLM provider instance (default: from config.py)
        """
        self.context_engine = ContextEngine(data_path=data_path)
        config = get_classification_config()
        self.llm = llm_provider or get_llm_provider(config=config)
        self.bti_search = BTISearchEngine()
        self.ecj_search = ECJSearchEngine()
        self.duty_service = TaricDutyService()
        self._children_cache: dict[str, list[tuple[str, str]]] = {}
        self._model_provider = config.provider.value
        self._model_id = config.model
        self._taric_version = get_config().taric_version
        self._closed = False
        self._prompt_sha = hashlib.sha256(
            CLASSIFICATION_SYSTEM_PROMPT.encode("utf-8")
        ).hexdigest()[:12]
        logger.info(f"Initialized classifier with {config.provider.value}/{config.model}")

    async def classify(self, item: Item) -> ClassificationResult:
        """
        Classify an item into a TARIC code.

        Args:
            item: Item to classify with description and optional details

        Returns:
            ClassificationResult with code, reasoning, and confidence
        """
        # Get relevant context based on item description (async — uses LLM pre-pass)
        context = await self.context_engine.get_classification_context(
            item.description, item.material, item.intended_use
        )
        (
            pre_classification_evidence,
            retrieval_query_hash,
            retrieval_corpus_version,
        ) = await self._retrieve_pre_classification_evidence(item, context)
        evidence_block = self._format_pre_classification_evidence_block(
            pre_classification_evidence
        )

        # Build prompt
        supporting_context_line = f"\nAdditional context from supporting documents: {item.additional_context}" if item.additional_context else ""
        prompt = CLASSIFICATION_PROMPT_TEMPLATE.format(
            description=item.description,
            material_line=f"Material: {item.material}" if item.material else "",
            use_line=f"Intended use: {item.intended_use}" if item.intended_use else "",
            origin_line=f"Country of origin: {item.country_of_origin}" if item.country_of_origin else "",
            context=context,
            pre_classification_evidence=evidence_block,
        ) + supporting_context_line

        # Format system prompt with language
        language_name = {"en": "English", "bg": "Bulgarian"}.get(item.language or "en", "English")
        system_prompt = CLASSIFICATION_SYSTEM_PROMPT.format(language=language_name)

        logger.debug(f"Classifier input: desc='{item.description[:100]}', "
                    f"material='{item.material}', use='{item.intended_use}', "
                    f"additional_context='{(item.additional_context or '')[:200]}', "
                    f"prompt_length={len(prompt)}")

        # Call LLM
        if item.image_base64:
            response = await self.llm.generate_with_image(
                prompt=prompt,
                image_base64=item.image_base64,
                system=system_prompt,
                temperature=0.1,
                json_mode=True,
            )
        else:
            response = await self.llm.generate(
                prompt=prompt,
                system=system_prompt,
                temperature=0.1,
                json_mode=True,
            )

        logger.debug(f"Classifier raw LLM response: {response[:500]}")

        # Parse response
        result = self._parse_response(response)
        result.pre_classification_evidence = pre_classification_evidence
        result.pre_classification_retrieval_query_hash = retrieval_query_hash
        result.pre_classification_retrieval_corpus_version = retrieval_corpus_version
        self._apply_precedent_conflict_warnings(result)

        # Validate and Refine if necessary
        if (
            result.taric_code
            and not result.needs_clarification
            and result.taric_code.endswith("00")
        ):
            # Resolve last 2 digits if LLM defaulted to '00' suffix
            result = await self._resolve_additional_digits(item, result)

        if result.taric_code and not result.needs_clarification:
            # Check if declarable
            is_valid = await self.duty_service.check_declarable(result.taric_code)

            if not is_valid:
                logger.warning(f"Initial code {result.taric_code} is NOT declarable. Attempting refinement...")
                result = await self._validate_and_refine(item, result, context)

        self._apply_precedent_selection_warning(result)

        # Search for relevant BTI/ECJ references after decision only for display enrichment.
        if result.taric_code and not result.needs_clarification:
            bti_decisions = await asyncio.to_thread(
                self.bti_search.search_by_code,
                result.taric_code,
                limit=5,
                importer_eori=item.importer_eori,
            )
            result.bti_references = bti_decisions
            result.post_classification_citations.extend(
                self._post_bti_citations(result.taric_code, bti_decisions)
            )
            logger.info(f"Attached {len(bti_decisions)} BTI references for code {result.taric_code}")

            # Search for relevant ECJ rulings
            ecj_rulings = await self.ecj_search.search(
                taric_code=result.taric_code,
                product_description=item.description,
                max_results=3
            )
            result.ecj_rulings = ecj_rulings
            result.post_classification_citations.extend(
                self._post_ecj_citations(result.taric_code, ecj_rulings)
            )
            logger.info(f"Attached {len(ecj_rulings)} ECJ rulings for code {result.taric_code}")

            try:
                warnings_result = self.duty_service.get_regulatory_warnings(
                    result.taric_code,
                    item.country_of_origin or "",
                )
                if inspect.isawaitable(warnings_result):
                    result.regulatory_warnings = await warnings_result
                else:
                    result.regulatory_warnings = list(warnings_result or [])
                result.measure_risks = [
                    warning.to_measure_risk()
                    for warning in result.regulatory_warnings
                ]
                if result.regulatory_warnings:
                    logger.info(
                        "Attached %s TARIC regulatory warnings for code %s",
                        len(result.regulatory_warnings),
                        result.taric_code,
                    )
            except Exception as exc:
                logger.warning(
                    "Failed to attach TARIC regulatory warnings for %s: %s",
                    result.taric_code,
                    exc,
                )

        self._stamp_result(result, item)
        return result

    async def _retrieve_pre_classification_evidence(
        self,
        item: Item,
        context: str,
    ) -> tuple[list[PreClassificationEvidence], str, str]:
        """Retrieve BTI and ECJ evidence before the classification LLM call.

        Args:
            item: Product input being classified.
            context: Legal context returned by the context engine.

        Returns:
            Tuple of evidence items, retrieval query hash, and corpus version.

        Raises:
            None. Retrieval failures are logged and treated as no evidence.
        """

        chapter_hints = self._extract_chapter_hints(context)
        if not chapter_hints:
            chapter_hints = self.context_engine.identify_likely_chapters(item.description)

        query_payload = {
            "description": item.description,
            "material": item.material,
            "intended_use": item.intended_use,
            "country": item.country_of_origin,
            "language": item.language,
            "chapter_hints": chapter_hints,
        }
        retrieval_query_hash = hashlib.sha256(
            json.dumps(query_payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()[:12]

        bti_decisions: list[BTIDecision] = []
        try:
            bti_decisions = await asyncio.to_thread(
                self.bti_search.search_by_product,
                item.description,
                material=item.material,
                intended_use=item.intended_use,
                chapter_hints=chapter_hints,
                country=item.country_of_origin,
                language=item.language,
                importer_eori=item.importer_eori,
                limit=8,
            )
        except Exception as exc:
            logger.warning("Pre-classification BTI retrieval failed: %s", exc)

        candidate_headings = self._candidate_headings(bti_decisions, chapter_hints)
        ecj_rulings: list[ECJRuling] = []
        try:
            ecj_rulings = await self.ecj_search.search_pre_classification(
                product_description=item.description,
                candidate_headings=candidate_headings,
                max_results=5,
            )
        except Exception as exc:
            logger.warning("Pre-classification ECJ retrieval failed: %s", exc)

        evidence = [
            self._bti_to_pre_evidence(decision, item)
            for decision in bti_decisions
        ]
        evidence.extend(
            self._ecj_to_pre_evidence(ruling, item)
            for ruling in ecj_rulings
        )
        corpus_version = "|".join(
            version
            for version in (
                self._safe_corpus_version(self.bti_search),
                self._safe_corpus_version(self.ecj_search),
            )
            if version
        )
        return evidence, retrieval_query_hash, corpus_version

    def _format_pre_classification_evidence_block(
        self,
        evidence: list[PreClassificationEvidence],
    ) -> str:
        """Format precedent evidence for injection into the classification prompt.

        Args:
            evidence: Pre-classification evidence records.

        Returns:
            Prompt-ready evidence block.

        Raises:
            None.
        """

        if not evidence:
            return "No BTI or ECJ precedent evidence found before code selection."

        lines = [
            "Pre-classification evidence was retrieved before selecting the TARIC code.",
            "Use it as selection evidence when comparing candidate codes.",
        ]
        for index, record in enumerate(evidence[:8], start=1):
            lines.extend(
                [
                    f"\nEvidence {index}",
                    f"- Candidate code: {record.candidate_code}",
                    f"- Source type: {record.source_type.upper()}",
                    f"- Source reference: {record.source_reference}",
                    f"- Jurisdiction/member state/date: "
                    f"{record.jurisdiction or 'N/A'} / {record.member_state or 'N/A'} / "
                    f"{record.evidence_date or 'N/A'}",
                    f"- Product similarity summary: {record.product_similarity_summary}",
                    f"- Legal status: {record.legal_status}",
                    f"- Reason it may apply: {record.reason_may_apply}",
                    f"- Reason it may not apply: {record.reason_may_not_apply}",
                ]
            )
        candidate_count = len({record.candidate_code for record in evidence if record.candidate_code})
        if candidate_count >= 3:
            lines.append(
                "\nAt least three precedent-backed candidate codes are available; compare the top 3 explicitly."
            )
        return "\n".join(lines)

    def _apply_precedent_conflict_warnings(self, result: ClassificationResult) -> None:
        """Downgrade confidence and require review for conflicting BTI precedents.

        Args:
            result: Classification result to mutate.

        Returns:
            None.

        Raises:
            None.
        """

        bti_evidence = [
            evidence
            for evidence in result.pre_classification_evidence
            if evidence.source_type == "bti"
            and evidence.bti_decision is not None
            and evidence.bti_decision.legal_weight != "expired"
        ]
        if not bti_evidence:
            return

        codes = [
            self._digits(evidence.candidate_code)
            for evidence in bti_evidence
            if self._digits(evidence.candidate_code)
        ]
        conflicting = (
            len({code[:6] for code in codes if len(code) >= 6}) > 1
            or len({code[:8] for code in codes if len(code) >= 8}) > 1
            or len({code[:10] for code in codes if len(code) >= 10}) > 1
        )
        if not conflicting:
            return

        affected_codes = sorted({code for code in codes if code})
        source_refs = [
            evidence.source_reference
            for evidence in bti_evidence
            if evidence.source_reference
        ]
        message = (
            "Similar BTI precedents point to different candidate codes "
            f"({', '.join(affected_codes)}). Manual review or an own BTI application is recommended."
        )
        if not any(warning.warning_type == "conflicting_bti" for warning in result.classification_warnings):
            result.classification_warnings.append(
                ClassificationWarning(
                    warning_type="conflicting_bti",
                    severity="review_required",
                    message=message,
                    affected_codes=affected_codes,
                    source_references=source_refs,
                )
            )
        result.requires_final_confirmation = True
        result.final_confirmation_reason = message
        if result.confidence == ConfidenceLevel.HIGH:
            result.confidence = ConfidenceLevel.MEDIUM
        elif result.confidence == ConfidenceLevel.MEDIUM:
            result.confidence = ConfidenceLevel.LOW
        conflict_note = "Confidence downgraded because conflicting BTI precedents were retrieved before classification."
        result.confidence_reasoning = (
            f"{result.confidence_reasoning} {conflict_note}"
            if result.confidence_reasoning
            else conflict_note
        )

    def _apply_precedent_selection_warning(self, result: ClassificationResult) -> None:
        """Require review when the selected code ignores stronger precedent evidence.

        Args:
            result: Classification result to mutate.

        Returns:
            None.

        Raises:
            None.
        """

        if (
            result.needs_clarification
            or not result.taric_code
            or any(warning.warning_type == "conflicting_bti" for warning in result.classification_warnings)
        ):
            return

        selected_code = self._digits(result.taric_code)
        strongest_codes = self._strongest_precedent_codes(result.pre_classification_evidence)
        if len(strongest_codes) != 1:
            return

        strongest_code = strongest_codes[0]
        if self._codes_compatible(selected_code, strongest_code):
            return

        message = (
            "The selected TARIC code does not align with the strongest "
            f"pre-classification precedent-backed candidate ({strongest_code}). "
            "Manual review is required before relying on the classification."
        )
        if not any(warning.warning_type == "precedent_mismatch" for warning in result.classification_warnings):
            result.classification_warnings.append(
                ClassificationWarning(
                    warning_type="precedent_mismatch",
                    severity="review_required",
                    message=message,
                    affected_codes=[selected_code, strongest_code],
                    source_references=[
                        evidence.source_reference
                        for evidence in result.pre_classification_evidence
                        if self._codes_compatible(strongest_code, evidence.candidate_code)
                    ],
                )
            )
        result.requires_final_confirmation = True
        result.final_confirmation_reason = message
        if result.confidence == ConfidenceLevel.HIGH:
            result.confidence = ConfidenceLevel.MEDIUM
        elif result.confidence == ConfidenceLevel.MEDIUM:
            result.confidence = ConfidenceLevel.LOW
        mismatch_note = (
            "Confidence downgraded because the final code did not match the strongest "
            "pre-classification precedent evidence."
        )
        result.confidence_reasoning = (
            f"{result.confidence_reasoning} {mismatch_note}"
            if result.confidence_reasoning
            else mismatch_note
        )

    @classmethod
    def _strongest_precedent_codes(
        cls,
        evidence_items: list[PreClassificationEvidence],
    ) -> list[str]:
        scores: dict[str, int] = {}
        for evidence in evidence_items:
            code = cls._digits(evidence.candidate_code)
            if len(code) < 4:
                continue
            weight = cls._precedent_weight(evidence)
            if weight <= 0:
                continue
            scores[code] = scores.get(code, 0) + weight

        if not scores:
            return []
        top_score = max(scores.values())
        return sorted(code for code, score in scores.items() if score == top_score)

    @staticmethod
    def _precedent_weight(evidence: PreClassificationEvidence) -> int:
        if evidence.source_type == "bti":
            if evidence.bti_decision is not None:
                if evidence.bti_decision.legal_weight == "binding":
                    return 6
                if evidence.bti_decision.legal_weight == "persuasive":
                    return 3
                if evidence.bti_decision.legal_weight == "expired":
                    return 0
            if evidence.legal_status == "binding_on_user":
                return 6
            if evidence.legal_status == "persuasive_only":
                return 3
            if evidence.legal_status == "expired":
                return 0
            return 1
        if evidence.source_type == "ecj":
            return 2
        return 0

    @classmethod
    def _codes_compatible(cls, left: str, right: str) -> bool:
        left_digits = cls._digits(left)
        right_digits = cls._digits(right)
        if len(left_digits) < 4 or len(right_digits) < 4:
            return False
        comparison_length = min(len(left_digits), len(right_digits), 10)
        return left_digits[:comparison_length] == right_digits[:comparison_length]

    @staticmethod
    def _extract_chapter_hints(context: str) -> list[str]:
        chapters: list[str] = []
        for match in re.finditer(r"\bChapter\s+(\d{1,2})\b", context, re.IGNORECASE):
            chapter = match.group(1).zfill(2)
            if chapter not in chapters:
                chapters.append(chapter)
        return chapters[:5]

    @staticmethod
    def _candidate_headings(
        bti_decisions: list[BTIDecision],
        chapter_hints: list[str],
    ) -> list[str]:
        headings: list[str] = []
        for decision in bti_decisions:
            code = TARICClassifier._digits(decision.nomenclature_code)
            if len(code) >= 4 and code[:4] not in headings:
                headings.append(code[:4])
        for chapter in chapter_hints:
            clean_chapter = TARICClassifier._digits(chapter).zfill(2)
            if clean_chapter and clean_chapter not in headings:
                headings.append(clean_chapter)
        return headings[:6]

    @staticmethod
    def _bti_to_pre_evidence(
        decision: BTIDecision,
        item: Item,
    ) -> PreClassificationEvidence:
        code = TARICClassifier._digits(decision.nomenclature_code)
        similarity = TARICClassifier._similarity_summary(
            item,
            decision.description_of_goods,
            decision.keywords,
        )
        return PreClassificationEvidence(
            candidate_code=code,
            source_type="bti",
            source_reference=decision.bti_reference,
            jurisdiction="EU Binding Tariff Information",
            member_state=decision.issuing_country or None,
            evidence_date=decision.date_of_issue or decision.valid_from,
            product_similarity_summary=similarity,
            legal_status=decision.binding_status,
            reason_may_apply=(
                "The BTI describes goods with similar objective characteristics "
                f"and assigns nomenclature code {code}."
            ),
            reason_may_not_apply=decision.legal_disclaimer(),
            bti_decision=decision,
        )

    @staticmethod
    def _ecj_to_pre_evidence(
        ruling: ECJRuling,
        item: Item,
    ) -> PreClassificationEvidence:
        candidate_code = ""
        for code in ruling.taric_codes_discussed:
            digits = TARICClassifier._digits(code)
            if digits:
                candidate_code = digits
                break
        if not candidate_code:
            candidate_code = "principle"
        return PreClassificationEvidence(
            candidate_code=candidate_code,
            source_type="ecj",
            source_reference=ruling.case_number,
            jurisdiction="Court of Justice of the European Union",
            evidence_date=ruling.date,
            product_similarity_summary=TARICClassifier._similarity_summary(
                item,
                ruling.summary,
                ruling.relevance,
            ),
            legal_status="case_law",
            reason_may_apply=ruling.relevance or "The ruling discusses a relevant classification principle.",
            reason_may_not_apply=(
                "The ruling must be distinguished if the product's objective characteristics "
                "or candidate headings differ from the goods in the case."
            ),
            ecj_ruling=ruling,
        )

    @staticmethod
    def _post_bti_citations(
        taric_code: str,
        decisions: list[BTIDecision],
    ) -> list[PostClassificationCitation]:
        return [
            PostClassificationCitation(
                source_type="bti",
                reference=decision.bti_reference,
                candidate_code=taric_code,
                title=f"BTI decision {decision.bti_reference}",
                legal_status=f"display_enrichment:{decision.binding_status}",
                summary=decision.description_of_goods,
            )
            for decision in decisions
        ]

    @staticmethod
    def _post_ecj_citations(
        taric_code: str,
        rulings: list[ECJRuling],
    ) -> list[PostClassificationCitation]:
        return [
            PostClassificationCitation(
                source_type="ecj",
                reference=ruling.case_number,
                candidate_code=taric_code,
                title=ruling.title,
                legal_status="display_enrichment:case_law",
                summary=ruling.summary,
            )
            for ruling in rulings
        ]

    @staticmethod
    def _safe_corpus_version(search_engine: object) -> str:
        corpus_version = getattr(search_engine, "corpus_version", None)
        if not callable(corpus_version):
            return ""
        try:
            version = corpus_version()
        except Exception as exc:
            logger.warning("Could not read precedent corpus version: %s", exc)
            return ""
        return str(version) if version else ""

    @staticmethod
    def _similarity_summary(
        item: Item,
        text: str,
        keywords: str | None = None,
    ) -> str:
        query_terms = {
            term.lower()
            for term in re.findall(
                r"[A-Za-z0-9][A-Za-z0-9\-]{2,}",
                " ".join(
                    part
                    for part in (
                        item.description,
                        item.material or "",
                        item.intended_use or "",
                    )
                    if part
                ),
            )
        }
        source_text = f"{text} {keywords or ''}".lower()
        matched_terms = sorted(term for term in query_terms if term in source_text)
        if matched_terms:
            return f"Matched product terms: {', '.join(matched_terms[:6])}."
        return "Retrieved as a product-description or candidate-heading precedent; verify product comparability."

    @staticmethod
    def _digits(value: str) -> str:
        return "".join(character for character in str(value) if character.isdigit())

    def _stamp_result(self, result: ClassificationResult, item: Item) -> None:
        """Stamp classification lineage fields on a completed result.

        Args:
            result: Classification result to mutate.
            item: Input item used for the classification.

        Returns:
            None.

        Raises:
            TypeError: If lineage fields cannot be serialised deterministically.
        """
        result.model_provider = self._model_provider
        result.model_id = self._model_id
        result.prompt_sha = self._prompt_sha
        result.taric_version = self._taric_version
        result.decided_at = datetime.now(UTC)
        result.decision_id = compute_decision_id(
            domain="classification",
            input_fields={
                "description": item.description,
                "material": item.material,
                "intended_use": item.intended_use,
                "country_of_origin": item.country_of_origin,
                "additional_context": item.additional_context,
            },
            result_fields={
                "taric_code": result.taric_code,
                "description": result.description,
                "confidence": result.confidence,
                "needs_clarification": result.needs_clarification,
                "pre_classification_evidence": [
                    evidence.model_dump(
                        mode="json",
                        exclude={"bti_decision", "ecj_ruling"},
                    )
                    for evidence in result.pre_classification_evidence
                ],
                "pre_classification_retrieval_query_hash": (
                    result.pre_classification_retrieval_query_hash
                ),
                "pre_classification_retrieval_corpus_version": (
                    result.pre_classification_retrieval_corpus_version
                ),
            },
            model_id=result.model_id,
            prompt_sha=result.prompt_sha,
            content_version="|".join(
                part
                for part in (
                    result.taric_version,
                    result.pre_classification_retrieval_corpus_version,
                )
                if part
            ),
            decided_at=result.decided_at,
        )

    async def classify_with_cn_refinement(self, item: Item) -> ClassificationResult:
        """
        Two-step classification: first to 6-digit, then refine with CN notes.
        Use this if one-shot accuracy is insufficient.
        """
        # Step 1: Classify to 6-digit
        result = await self.classify(item)

        if result.needs_clarification:
            return result

        # Step 2: Get CN context and refine if needed
        hs_code_6 = result.taric_code[:6]
        cn_context = self.context_engine.get_cn_refinement_context(hs_code_6)

        if not cn_context:
            return result  # No CN refinement available

        # Refine with CN notes
        refine_prompt = f"""Refine this 6-digit HS code to an 8-digit CN code and 10-digit TARIC code.

## Item
{item.description}

## Current Classification
HS 6-digit: {hs_code_6}
Description: {result.description}

## CN Explanatory Notes
{cn_context}

## Instructions
Determine the correct 8-digit CN code, then add TARIC suffix (usually 00).
Respond with JSON:
```json
{{
    "taric_code": "XXXXXXXXXX",
    "description": "Updated description",
    "confidence": "{result.confidence.value}",
    "reasoning": "{result.reasoning}\\n\\nCN Refinement: [your reasoning]",
    "alternatives": [],
    "legal_notes_used": {json.dumps(result.legal_notes_used)},
    "needs_clarification": false
}}
```"""

        # Format system prompt with language
        language_name = {"en": "English", "bg": "Bulgarian"}.get(item.language or "en", "English")
        system_prompt = CLASSIFICATION_SYSTEM_PROMPT.format(language=language_name)

        response = await self.llm.generate(
            prompt=refine_prompt,
            system=system_prompt,
            temperature=0.1,
            json_mode=True,
        )

        result = self._parse_response(response)
        self._stamp_result(result, item)
        return result

    async def _validate_and_refine(self, item: Item, initial_result: ClassificationResult, context: str) -> ClassificationResult:
        """
        Recursively validate code and refine if invalid using generative candidates.
        """
        code = initial_result.taric_code
        valid_prefix = ""

        # 1. Identify valid prefix
        # Try stripping digits (10 -> 8 -> 6 -> 4)
        for length in [10, 8, 6, 4]:
            if length > len(code):
                continue
            sub_code = code[:length]
            # Use local cache to verify if this prefix has any valid children
            # This is more reliable than check_exists which pads with 0s and fails on intermediate nodes
            valid_children = await self.duty_service.get_valid_children(sub_code, max_results=1)
            if valid_children:
                valid_prefix = sub_code
                logger.info(f"Found valid prefix: {valid_prefix} (len {length})")
                break

        if not valid_prefix:
            logger.warning("No valid prefix found even at 4 digits.")
            initial_result.confidence = ConfidenceLevel.LOW
            initial_result.reasoning += "\n\n[WARNING] The generated TARIC code could not be validated against the official database."
            return initial_result

        # 2. Generative Refinement Loop
        logger.info(f"Attempting generative refinement for prefix {valid_prefix}...")

        # Ask LLM for candidates
        candidates, llm_fallback_used = await self._generate_candidates(item.description, valid_prefix, context)

        final_code = None
        final_desc = None
        for candidate, desc in candidates:
            # Validate each candidate directly. MUST be declarable.
            if await self.duty_service.check_exists(candidate) and await self.duty_service.check_declarable(candidate):
                final_code = candidate
                final_desc = desc
                break

        # 3. Handle Result
        if final_code:
            logger.info(f"Refinement successful: Found valid code {final_code}")
            # Clone result and update
            # Note: We need to update the instance, not just return a dict
            initial_result.taric_code = final_code
            formatted = f"{final_code[:4]}.{final_code[4:6]}.{final_code[6:8]}.{final_code[8:10]}"
            initial_result.taric_code_formatted = formatted
            if final_desc and "description extraction failed" not in final_desc:
                initial_result.description = final_desc

            if llm_fallback_used:
                # LLM-generated codes without cache validation are less reliable
                initial_result.confidence = ConfidenceLevel.MEDIUM
                initial_result.confidence_reasoning = (
                    "Code was generated by LLM without TARIC cache validation "
                    "\u2014 verify against official nomenclature."
                )
            else:
                initial_result.confidence = ConfidenceLevel.MEDIUM  # Refined is usually trustworthy but not perfect
            # Log refinement details (not shown to user)
            logger.info(f"[Refinement] Initial code {code} -> {final_code} (prefix: {valid_prefix}), llm_fallback={llm_fallback_used}")
            return initial_result
        else:
            # Last resort: try to get ANY valid child from cache, bypassing LLM ranking
            logger.warning("LLM candidate validation failed. Trying direct cache fallback...")
            for prefix_len in [8, 6, 4]:
                short_prefix = code[:prefix_len]
                fallback_codes = await self.duty_service.get_valid_children(short_prefix, max_results=3)
                if fallback_codes:
                    fallback_code = fallback_codes[0][0]  # Take first valid code
                    fallback_desc = fallback_codes[0][1]
                    logger.info(f"Cache fallback successful: {fallback_code}")
                    initial_result.taric_code = fallback_code
                    formatted = f"{fallback_code[:4]}.{fallback_code[4:6]}.{fallback_code[6:8]}.{fallback_code[8:10]}"
                    initial_result.taric_code_formatted = formatted
                    initial_result.description = fallback_desc
                    initial_result.confidence = ConfidenceLevel.LOW
                    # Log fallback details (not shown to user)
                    logger.info(f"[Fallback] Initial code {code} -> {fallback_code} (prefix: {short_prefix})")
                    return initial_result

            logger.warning(f"Generative refinement failed. No valid candidates found for code {code} (prefix: {valid_prefix}).")
            initial_result.confidence = ConfidenceLevel.LOW
            # Don't append technical message to user-visible reasoning
            return initial_result

    async def _resolve_additional_digits(
        self,
        item: Item,
        result: ClassificationResult,
    ) -> ClassificationResult:
        """
        After LLM produces an 8-digit code (padded to 10 with '00'),
        resolve the last 2 digits by enumerating declarable 10-digit children
        via SOAP. Handles three scenarios:

        - 0 children → code is already a leaf at 8 digits; append '00'.
        - 1 child → use the single child code directly.
        - Multiple children → ask LLM to disambiguate. If LLM cannot,
          return all candidates with MEDIUM confidence for user selection.

        Results are cached per 8-digit code for the session.

        Args:
            item: The original Item (for product description in disambiguation).
            result: The ClassificationResult parsed from the LLM response.

        Returns:
            Updated ClassificationResult with resolved 10-digit code.
        """
        code = result.taric_code.strip()
        if not code or len(code) < 8:
            return result

        code_8 = code[:8]

        # Check session cache first
        if code_8 in self._children_cache:
            children = self._children_cache[code_8]
            logger.info(f"Cache hit for 8-digit prefix {code_8}: {len(children)} children")
        else:
            children = await self.duty_service.get_valid_children(code_8, max_results=30)
            self._children_cache[code_8] = children
            logger.info(f"SOAP lookup for 8-digit prefix {code_8}: {len(children)} children found")

        if len(children) == 0:
            # No children → 8-digit code is already a leaf, append '00'
            logger.info(f"No 10-digit children for {code_8}; appending '00' suffix")
            result.taric_code = code_8 + "00"
            result.taric_code_formatted = (
                f"{code_8[:4]}.{code_8[4:6]}.{code_8[6:8]}.00"
            )
            return result

        if len(children) == 1:
            # Single child → use it
            resolved_code, resolved_desc = children[0]
            logger.info(f"Single child for {code_8}: using {resolved_code}")
            result.taric_code = resolved_code
            result.taric_code_formatted = (
                f"{resolved_code[:4]}.{resolved_code[4:6]}."
                f"{resolved_code[6:8]}.{resolved_code[8:10]}"
            )
            if resolved_desc and "description extraction failed" not in resolved_desc:
                result.description = resolved_desc
            return result

        # Multiple children → disambiguate with LLM
        children_list = "\n".join(
            f"- {code_10}: {desc}" for code_10, desc in children
        )
        prompt = CHILD_DISAMBIGUATION_PROMPT.format(
            description=item.description,
            code_8=code_8,
            children_list=children_list,
        )
        try:
            response = await self.llm.generate(
                prompt=prompt,
                system="You are a TARIC code disambiguator. Output only valid JSON.",
                temperature=0.0,
                json_mode=True,
            )
            parsed = self._parse_disambiguation_response(response, children)
            if parsed:
                resolved_code, resolved_desc = parsed
                logger.info(f"LLM disambiguated {code_8} → {resolved_code}")
                result.taric_code = resolved_code
                result.taric_code_formatted = (
                    f"{resolved_code[:4]}.{resolved_code[4:6]}."
                    f"{resolved_code[6:8]}.{resolved_code[8:10]}"
                )
                if resolved_desc and "description extraction failed" not in resolved_desc:
                    result.description = resolved_desc
                return result
        except Exception as e:
            logger.warning(f"LLM disambiguation failed for {code_8}: {e}")

        # LLM could not disambiguate: return all candidates with MEDIUM confidence
        logger.info(
            f"Could not disambiguate {code_8}; returning {len(children)} "
            f"candidates for user selection"
        )
        children_codes = [code_10 for code_10, _ in children]
        result.confidence = ConfidenceLevel.MEDIUM
        result.confidence_reasoning = (
            f"Multiple 10-digit TARIC codes exist under {code_8}: "
            f"{', '.join(children_codes)}. "
            "Please select the correct one."
        )
        result.alternatives = [
            Alternative(code=c, description=d, reason_rejected="Pending user selection")
            for c, d in children[1:]
        ]
        resolved_code, resolved_desc = children[0]
        result.taric_code = resolved_code
        result.taric_code_formatted = (
            f"{resolved_code[:4]}.{resolved_code[4:6]}."
            f"{resolved_code[6:8]}.{resolved_code[8:10]}"
        )
        if resolved_desc and "description extraction failed" not in resolved_desc:
            result.description = resolved_desc
        return result

    @staticmethod
    def _parse_disambiguation_response(
        response: str,
        children: list[tuple[str, str]],
    ) -> tuple[str, str] | None:
        """Parse LLM disambiguation response and match to a valid child.

        Args:
            response: Raw LLM response text.
            children: List of (code, description) tuples from get_valid_children.

        Returns:
            Tuple of (code, description) if a valid match is found, else None.
        """
        valid_codes = {code for code, _ in children}
        try:
            data = json.loads(response)
            selected = data.get("selected_code")
            if selected:
                selected = str(selected).replace(".", "").strip()
                if selected in valid_codes:
                    for code, desc in children:
                        if code == selected:
                            return (code, desc)
        except json.JSONDecodeError:
            pass

        json_match = re.search(r'"selected_code"\s*:\s*"(\d{10})"', response)
        if json_match:
            code = json_match.group(1)
            if code in valid_codes:
                for c, desc in children:
                    if c == code:
                        return (code, desc)

        return None

    async def _generate_candidates(self, description: str, prefix: str, context: str) -> tuple[list[tuple[str, str]], bool]:
        """
        Get valid TARIC codes under a prefix using local cache + LLM ranking.

        Uses a hybrid approach:
        1. First, get all valid declarable codes from local TARIC cache
        2. Then, ask LLM to rank them by relevance to the product description

        Returns:
            Tuple of (candidates, llm_fallback_used). When no cache match is found,
            candidates are generated purely by LLM and llm_fallback_used is True.
        """
        # Step 1: Get valid codes from local cache, trying progressively shorter prefixes
        valid_codes = None
        for prefix_len in [len(prefix), 8, 6, 4]:
            if prefix_len > len(prefix):
                continue
            check_prefix = prefix[:prefix_len]
            valid_codes = await self.duty_service.get_valid_children(check_prefix, max_results=30)
            if valid_codes:
                logger.info(f"Found valid codes using prefix {check_prefix} (original: {prefix})")
                break

        if not valid_codes:
            logger.warning(f"No valid children found in cache for prefix {prefix} or shorter prefixes")
            # Fall back to LLM generation (less reliable)
            llm_candidates = await self._generate_candidates_llm(description, prefix, context)
            return [(code, "Generated code (description extraction failed)") for code in llm_candidates], True

        logger.info(f"Found {len(valid_codes)} valid codes under prefix {prefix}: {valid_codes[:5]}...")

        if len(valid_codes) == 1:
            return valid_codes, False  # Only one option, return just the code + desc

        # Step 2: Ask LLM to rank the valid codes using descriptions
        codes_list = "\n".join([f"- {code}: {desc}" for code, desc in valid_codes])
        prompt = f"""Given this product description:
"{description}"

Which of these valid TARIC codes is most appropriate? Rank them by likelihood.

Valid codes with descriptions:
{codes_list}

Output ONLY a JSON list of the codes (10-digit numbers only) in order of relevance (most relevant first):
"""
        try:
            response = await self.llm.generate(
                prompt=prompt,
                system="You are a TARIC code selector. Output only JSON lists of codes.",
                temperature=0.1
            )

            json_match = re.search(r'\[.*\]', response, re.DOTALL)
            if json_match:
                ranked = json.loads(json_match.group(0))
                # Filter to only include codes that are in our valid list
                valid_code_map = {code: desc for code, desc in valid_codes}
                ranked_valid = [(c, valid_code_map[c]) for c in ranked if c in valid_code_map]

                if ranked_valid:
                    logger.info(f"LLM ranked {len(ranked_valid)} valid codes, top: {ranked_valid[0][0]}")
                    return ranked_valid, False
                else:
                    # LLM returned codes not in our valid set - fall back to unranked
                    logger.warning(f"LLM ranking returned no valid codes (got {ranked[:3]}...), using unranked fallback")
                    return valid_codes, False

            logger.warning("Could not parse LLM ranking response, using unranked fallback")
            return valid_codes, False  # Return unranked if parsing fails

        except Exception as e:
            logger.error(f"Error ranking candidates: {e}")
            return valid_codes, False

    async def _generate_candidates_llm(self, description: str, prefix: str, context: str) -> list[str]:
        """Fallback: Ask LLM to generate candidates (less reliable)."""
        prompt = f"""
The TARIC code classification for the following item failed validation:
Item Description: "{description}"

The initially suggested code was invalid.
However, we have confirmed that the prefix "{prefix}" is valid in the TARIC database.

Please provide a list of 5 most likely valid 10-digit TARIC codes for this item, starting with "{prefix}".
Order them by likelihood (most probable first).
Ensure they are full 10-digit codes (no dots).

Additional Context:
{context[:2000]}

Output ONLY a JSON list of strings, e.g.:
["3302109000", "3302101000", ...]
"""
        try:
            response = await self.llm.generate(
                prompt=prompt,
                system="You are a TARIC code generator. Output only JSON lists.",
                temperature=0.0
            )

            json_match = re.search(r'\[.*\]', response, re.DOTALL)
            if json_match:
                candidates = json.loads(json_match.group(0))
                return [str(c) for c in candidates if isinstance(c, (str, int))]
            return []

        except Exception as e:
            logger.error(f"Error generating candidates: {e}")
            return []

    def _parse_response(self, response: str) -> ClassificationResult:
        """Parse LLM response into ClassificationResult."""

        # Extract JSON from response (might be wrapped in markdown)
        json_match = re.search(r'```json\s*(.*?)\s*```', response, re.DOTALL)
        if json_match:
            json_str = json_match.group(1)
        else:
            # Try to parse the whole response as JSON
            json_str = response

        try:
            logger.debug(f"Attempting JSON parse. First 300 chars: {json_str[:300]}")
            data = json.loads(json_str)
        except json.JSONDecodeError as je:
            # Fallback: try to extract key information using regex
            logger.warning(f"Failed to parse JSON response (error: {je}). Raw first 500 chars: {response[:500]}... Attempting regex fallback.")

            # Regex patterns to find TARIC code
            # 1. Look for explicit label "TARIC code:" followed by digits/spaces
            # 2. Look for 10-digit codes
            # 3. Look for 8-digit codes (CN)

            # Pattern 1: Explicit label (most reliable if present)
            label_match = re.search(r'(?:TARIC|CN)\s*(?:code|код)?[:\s-]*(\d[\d\s\.]{7,15})', response, re.IGNORECASE)

            extracted_code = None
            if label_match:
                extracted_code = label_match.group(1).replace(".", "").replace(" ", "")

            # Pattern 2: detailed formatted code like 8703 40 90 00
            if not extracted_code:
                fmt_match = re.search(r'\b\d{4}\s\d{2}\s\d{2}\s\d{2}\b', response)
                if fmt_match:
                    extracted_code = fmt_match.group(0).replace(" ", "")

            # Pattern 3: 10 digit sequence with valid HS chapter prefix (01-99)
            if not extracted_code:
                for ten_digit in re.finditer(r'\b\d{10}\b', response):
                    candidate = ten_digit.group(0)
                    chapter = int(candidate[:2])
                    if 1 <= chapter <= 99:
                        extracted_code = candidate
                        break

            if extracted_code:
                # Pad to 10 if needed (e.g. if 8 digits found)
                if len(extracted_code) < 10:
                    extracted_code = extracted_code.ljust(10, "0")

                # Truncate if too long (unlikely with regex)
                extracted_code = extracted_code[:10]

                formatted = f"{extracted_code[:4]}.{extracted_code[4:6]}.{extracted_code[6:8]}.{extracted_code[8:10]}"

                logger.info(f"Regex fallback successful: Extracted {extracted_code}")

                # Attempt to extract description from text
                # Look for "Description: ..." or just assume the text contains it
                description = "Predicted TARIC code (description extraction failed)"

                # Try simple regex for description
                desc_match = re.search(r'(?:(?:best_guess_)?description"?[ \t]*[:\-][ \t]*"?)([^"\n]+)', response, re.IGNORECASE)
                if not desc_match:
                    desc_match = re.search(r'(?:Description|Item)\s*[:\-]\s*(.+?)(?:\n|$|Reasoning)', response, re.IGNORECASE)
                if desc_match:
                    description = desc_match.group(1).strip().rstrip('",')

                return ClassificationResult(
                    taric_code=extracted_code,
                    taric_code_formatted=formatted,
                    description=description,
                    confidence=ConfidenceLevel.LOW,
                    reasoning=response, # Keep original text as reasoning
                    needs_clarification=False,
                )

            # Complete parse failure with no extractable code — flag for review but
            # don't emit the meaningless 0000000000 placeholder.
            return ClassificationResult(
                taric_code="",
                taric_code_formatted="",
                description="Classification could not be determined automatically",
                confidence=ConfidenceLevel.LOW,
                reasoning=response,
                needs_clarification=True,
                clarification_question="Could you provide more details about the item?",
                confidence_reasoning=(
                    "The classifier was unable to parse a valid TARIC code from the available information. "
                    "Please review this item manually and provide additional details."
                ),
            )

        # Check if clarification needed
        if data.get("needs_clarification"):
            # Extract best-guess code if provided by the LLM
            best_guess = data.get("best_guess_code", "").replace(".", "").replace(" ", "")
            if best_guess:
                best_guess = best_guess.ljust(10, "0")[:10]
                # Validate that the chapter looks plausible (01-99)
                try:
                    chapter = int(best_guess[:2])
                    if not (1 <= chapter <= 99):
                        best_guess = ""
                except ValueError:
                    best_guess = ""

            best_guess_formatted = (
                f"{best_guess[:4]}.{best_guess[4:6]}.{best_guess[6:8]}.{best_guess[8:10]}"
                if best_guess else ""
            )
            clarification_q = data.get("clarification_question", "Please provide more details.")
            clarification_reason = data.get("clarification_reason", "")
            confidence_note = (
                f"⚠️ Clarification needed: {clarification_q} "
                f"({clarification_reason})"
                if best_guess else
                clarification_q
            )
            logger.info(
                f"Clarification needed. Best-guess code: '{best_guess}'. Question: {clarification_q[:100]}"
            )
            return ClassificationResult(
                taric_code=best_guess,
                taric_code_formatted=best_guess_formatted,
                description=data.get("best_guess_description", "Best-guess classification — clarification needed") if best_guess else "",
                confidence=ConfidenceLevel.LOW,
                reasoning=clarification_reason,
                needs_clarification=True,
                clarification_question=clarification_q,
                confidence_reasoning=confidence_note,
            )

        # Parse successful classification
        taric_code = data.get("taric_code", "").replace(".", "").replace(" ", "")

        # Validate length. If < 8 digits, it might be incomplete.
        # But we must return 10 chars for formatting.
        # If the model returned e.g. 330210, it effectively chose the root.
        # We'll pad it, but ideally the model should have been more specific.
        taric_code = taric_code.ljust(10, "0")[:10]

        # Format as XXXX.XX.XX.XX
        formatted = f"{taric_code[:4]}.{taric_code[4:6]}.{taric_code[6:8]}.{taric_code[8:10]}"

        # Parse alternatives
        alternatives = []
        for alt in data.get("alternatives", []):
            if isinstance(alt, dict):
                alternatives.append(Alternative(
                    code=alt.get("code", ""),
                    description=alt.get("description", ""),
                    reason_rejected=alt.get("reason_rejected", ""),
                ))

        # Parse confidence
        conf_str = data.get("confidence", "medium").lower()
        confidence = ConfidenceLevel.HIGH if conf_str == "high" else (
            ConfidenceLevel.LOW if conf_str == "low" else ConfidenceLevel.MEDIUM
        )

        return ClassificationResult(
            taric_code=taric_code,
            taric_code_formatted=formatted,
            description=data.get("description", ""),
            confidence=confidence,
            confidence_reasoning=data.get("confidence_reasoning"),
            reasoning=data.get("reasoning", ""),
            alternatives=alternatives,
            legal_notes_used=data.get("legal_notes_used", []),
            needs_clarification=False,
        )

    @staticmethod
    def _close_resource(resource: object, *, log: bool) -> None:
        """Close a dependency, passing the logging flag when supported."""
        close_method = getattr(resource, "close", None)
        if not callable(close_method):
            return

        try:
            parameters = inspect.signature(close_method).parameters
        except (TypeError, ValueError):
            close_method()
            return

        if "log" in parameters:
            close_method(log=log)
            return

        close_method()

    def close(self, *, log: bool = True) -> None:
        """Close classifier resources.

        Args:
            log: Whether to emit cleanup log messages.

        Returns:
            None.

        Raises:
            None.
        """
        if getattr(self, "_closed", False):
            return

        self._closed = True

        if hasattr(self, "bti_search") and self.bti_search:
            self._close_resource(self.bti_search, log=log)
            if log:
                logger.info("Closed BTI search engine")

        if hasattr(self, "ecj_search") and self.ecj_search:
            self._close_resource(self.ecj_search, log=log)
            if log:
                logger.info("Closed ECJ search engine")

        if hasattr(self, "llm") and self.llm:
            import asyncio
            # We can't await in sync close, but if this is called from async context (likely) or __del__ (sync)
            # logic gets tricky. Best effort:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                # No running loop, can't clean up async resources gracefully.
                pass
            except Exception as e:
                if log:
                    logger.warning(f"Could not close LLM provider: {e}")
            else:
                try:
                    self._llm_close_task = loop.create_task(self.llm.close())
                except Exception as e:
                    if log:
                        logger.warning(f"Could not close LLM provider: {e}")

    def __del__(self):
        """Cleanup on deletion."""
        with suppress(Exception):
            self.close(log=False)
