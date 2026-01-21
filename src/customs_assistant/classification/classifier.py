"""
TARIC Classifier - One-shot classification with clarification flow.
"""

import json
import logging
import re
from typing import Optional

from customs_assistant.classification.context import ContextEngine
from customs_assistant.classification.bti_search import BTISearchEngine
from customs_assistant.classification.ecj_search import ECJSearchEngine
from customs_assistant.core.models import (
    Item, ClassificationResult, Alternative, ConfidenceLevel, ClarificationRequest, ECJRuling
)
from customs_assistant.core.llm_providers import get_llm_provider, BaseLLMProvider
from customs_assistant.core.config import get_classification_config

logger = logging.getLogger(__name__)


CLASSIFICATION_SYSTEM_PROMPT = """You are an expert EU Customs Classification Specialist with deep knowledge of:
- The Harmonized System (HS) nomenclature
- The Combined Nomenclature (CN) for EU-specific codes
- The TARIC (Integrated Tariff of the European Union)
- General Interpretative Rules (GIRs) for classification

Your task is to classify items into the correct 10-digit TARIC code following these principles:
1. Always check Section and Chapter legal notes for exclusions first
2. Apply GIR 1 (terms of headings and section/chapter notes) before other rules
3. Consider the item's essential character for composite goods
4. Be precise - the difference between codes can mean different duty rates

When uncertain, ask clarifying questions rather than guessing.
HOWEVER, if the user explicitly states they cannot provide more information (e.g., "I don't know", "No more info"), you MUST provide your best estimation based on available data, set confidence to 'low', and explain the ambiguity."""


CLASSIFICATION_PROMPT_TEMPLATE = """Classify the following item into a 10-digit TARIC code.

## Item Description
{description}
{material_line}
{use_line}
{origin_line}

## Legal Context (HS and CN Notes)
{context}

## Instructions
1. First, identify the correct Section and Chapter, checking legal notes for exclusions
2. Then identify the 4-digit heading
3. Refine to 6-digit subheading using HS explanatory notes
4. Refine to 8-digit CN code using CN explanatory notes
5. Add the final 2 TARIC digits (usually 00 unless specific measures apply)

If you need more information to classify accurately, respond with a clarification question.
IMPORTANT: If the user indicates they have NO MORE INFORMATION, do NOT ask again. Classify what you have.

Otherwise, respond with a JSON object in this exact format:

```json
{{
    "taric_code": "XXXXXXXXXX",
    "description": "Official description from the nomenclature",
    "confidence": "high|medium|low",
    "reasoning": "Step-by-step reasoning citing specific legal notes",
    "alternatives": [
        {{"code": "YYYYYYYYYY", "description": "...", "reason_rejected": "..."}}
    ],
    "legal_notes_used": ["Chapter X Note 1", "..."],
    "needs_clarification": false
}}
```

If clarification is needed (AND user has not refused to provide info):
```json
{{
    "needs_clarification": true,
    "clarification_question": "What is the specific material composition?",
    "clarification_reason": "The classification depends on whether..."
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
        data_path: str = None,
        llm_provider: BaseLLMProvider = None,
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
        logger.info(f"Initialized classifier with {config.provider.value}/{config.model}")
    
    async def classify(self, item: Item) -> ClassificationResult:
        """
        Classify an item into a TARIC code.
        
        Args:
            item: Item to classify with description and optional details
            
        Returns:
            ClassificationResult with code, reasoning, and confidence
        """
        # Get relevant context based on item description
        context = self.context_engine.get_classification_context(item.description)
        
        # Build prompt
        prompt = CLASSIFICATION_PROMPT_TEMPLATE.format(
            description=item.description,
            material_line=f"Material: {item.material}" if item.material else "",
            use_line=f"Intended use: {item.intended_use}" if item.intended_use else "",
            origin_line=f"Country of origin: {item.country_of_origin}" if item.country_of_origin else "",
            context=context,
        )
        
        # Call LLM
        if item.image_base64:
            response = await self.llm.generate_with_image(
                prompt=prompt,
                image_base64=item.image_base64,
                system=CLASSIFICATION_SYSTEM_PROMPT,
                temperature=0.1,
            )
        else:
            response = await self.llm.generate(
                prompt=prompt,
                system=CLASSIFICATION_SYSTEM_PROMPT,
                temperature=0.1,
            )
        
        # Parse response
        result = self._parse_response(response)

        # Search for relevant BTI decisions if we have a code
        if result.taric_code and not result.needs_clarification:
            bti_decisions = self.bti_search.search_by_code(
                result.taric_code,
                limit=5
            )
            result.bti_references = bti_decisions
            logger.info(f"Attached {len(bti_decisions)} BTI references for code {result.taric_code}")

            # Search for relevant ECJ rulings
            ecj_rulings = await self.ecj_search.search(
                taric_code=result.taric_code,
                product_description=item.description,
                max_results=3
            )
            result.ecj_rulings = ecj_rulings
            logger.info(f"Attached {len(ecj_rulings)} ECJ rulings for code {result.taric_code}")

        return result
    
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
        
        response = await self.llm.generate(
            prompt=refine_prompt,
            system=CLASSIFICATION_SYSTEM_PROMPT,
            temperature=0.1,
        )
        
        return self._parse_response(response)
    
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
            data = json.loads(json_str)
        except json.JSONDecodeError:
            # Fallback: try to extract key information
            logger.warning(f"Failed to parse JSON response: {response[:500]}")
            return ClassificationResult(
                taric_code="0000000000",
                taric_code_formatted="0000.00.00.00",
                description="Unable to classify - please provide more details",
                confidence=ConfidenceLevel.LOW,
                reasoning=response,
                needs_clarification=True,
                clarification_question="Could you provide more details about the item?",
            )
        
        # Check if clarification needed
        if data.get("needs_clarification"):
            return ClassificationResult(
                taric_code="",
                taric_code_formatted="",
                description="",
                confidence=ConfidenceLevel.LOW,
                reasoning=data.get("clarification_reason", ""),
                needs_clarification=True,
                clarification_question=data.get("clarification_question", "Please provide more details."),
            )
        
        # Parse successful classification
        taric_code = data.get("taric_code", "").replace(".", "").replace(" ", "")
        
        # Ensure 10 digits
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
            reasoning=data.get("reasoning", ""),
            alternatives=alternatives,
            legal_notes_used=data.get("legal_notes_used", []),
            needs_clarification=False,
        )
    
    def close(self):
        """Close resources (BTI database connection)."""
        if hasattr(self, 'bti_search') and self.bti_search:
            self.bti_search.close()
            logger.info("Closed BTI search engine")
        
        if hasattr(self, 'ecj_search') and self.ecj_search:
            self.ecj_search.close()
            logger.info("Closed ECJ search engine")
    
    def __del__(self):
        """Cleanup on deletion."""
        try:
            self.close()
        except Exception:
            pass  # Ignore errors during cleanup
