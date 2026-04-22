"""
Mock LLM provider for testing and cost-saving.
Returns pre-defined responses based on prompt patterns.

Set CUSTOMS_USE_MOCK_LLM=true to activate globally.
"""

import json
import re
from typing import Optional
from customs_assistant.core.llm_providers import BaseLLMProvider

# Singleton instance — shared across all get_llm_provider() calls
_mock_instance: Optional["MockLLMProvider"] = None


def get_mock_instance() -> "MockLLMProvider":
    global _mock_instance
    if _mock_instance is None:
        _mock_instance = MockLLMProvider()
    return _mock_instance


class MockLLMProvider(BaseLLMProvider):
    """
    Mock LLM provider that returns canned responses.
    Useful for:
    - Unit testing without API costs
    - CI/CD pipelines
    - Development/debugging
    - Load testing

    Set environment variable: CUSTOMS_USE_MOCK_LLM=true
    """

    # --- Classification ---
    CLASSIFICATION_RESPONSES = {
        r"laptop|computer|notebook": {
            "taric_code": "8471300000",
            "description": "Portable automatic data-processing machines",
            "confidence": "high",
            "confidence_reasoning": "Clear description of portable computer",
            "reasoning": "GIR 1: Heading 8471 covers automatic data-processing machines. "
                         "Subheading 8471.30 covers portable machines weighing <= 10 kg.",
            "alternatives": [],
            "legal_notes_used": ["Chapter 84 Note 5"],
            "needs_clarification": False,
        },
        r"frozen beef|bovine|beef": {
            "taric_code": "0202305090",
            "description": "Frozen boneless bovine meat cuts",
            "confidence": "high",
            "confidence_reasoning": "Clear product description",
            "reasoning": "GIR 1: Chapter 02 covers meat. Code 0202 = frozen bovine meat.",
            "alternatives": [],
            "legal_notes_used": ["Chapter 2 Note 1"],
            "needs_clarification": False,
        },
        r"part|component|accessory": {
            "taric_code": "0000000000",
            "description": "Unknown — needs clarification",
            "confidence": "low",
            "confidence_reasoning": "Incomplete product information",
            "reasoning": "Classification of parts depends on the machine they are intended for.",
            "alternatives": [],
            "legal_notes_used": [],
            "needs_clarification": True,
            "clarification_question": "What machine or device is this part intended for?",
            "clarification_reason": "Classification depends on intended use.",
            "best_guess_code": "8487900000",
            "best_guess_description": "Parts of machinery, not elsewhere specified",
        },
    }

    # --- Origin ---
    ORIGIN_RESPONSES = {
        r"uk|britain|united kingdom": {
            "qualifies": True,
            "agreement": "uk_eu",
            "confidence": "high",
            "explanation": "Goods qualify under EU-UK Trade and Cooperation Agreement.",
            "rule_applied": "Wholly obtained (WO)",
            "required_evidence": ["EUR.1 movement certificate", "Invoice declaration"],
            "next_steps": ["Obtain EUR.1 or invoice declaration from exporter"],
        },
        r"switzerland|swiss": {
            "qualifies": True,
            "agreement": "eu_switzerland",
            "confidence": "high",
            "explanation": "Goods qualify under EU-Switzerland Free Trade Agreement.",
            "rule_applied": "Wholly obtained (WO)",
            "required_evidence": ["EUR.1", "Invoice declaration"],
            "next_steps": ["Obtain EUR.1 from exporter"],
        },
        r"turkey|turkish": {
            "qualifies": True,
            "agreement": "eu_turkey",
            "confidence": "high",
            "explanation": "Industrial goods qualify under EU-Turkey Customs Union (A.TR).",
            "rule_applied": "Free circulation (A.TR)",
            "required_evidence": ["A.TR movement certificate"],
            "next_steps": ["Obtain A.TR movement certificate from exporter"],
        },
    }

    # --- Invoice Analysis (ValuationOrchestrator.analyze_invoice) ---
    INVOICE_ANALYSIS_RESPONSE = {
        "base_price": 5000.00,
        "currency": "EUR",
        "invoice_date": "2024-01-15",
        "incoterm": "FOB",
        "quantity": 100,
        "unit": "pcs",
        "detected_additions": {
            "transport_to_border": 250.0,
            "insurance": 50.0,
            "commissions": 0,
            "royalties": 0,
            "packaging": 0,
        },
        "detected_deductions": {
            "transport_internal_eu": 0,
            "installation_costs": 0,
            "buying_commissions": 0,
            "eu_duties_taxes": 0,
        },
        "is_related_party": False,
        "relationship_type": "none",
        "missing_fields": [],
    }

    # --- Relationship Assessment ---
    RELATIONSHIP_ASSESSMENT_RESPONSE = {
        "is_related": False,
        "confidence": "high",
        "relationship_type": "none",
        "reasoning": "No evidence of related-party relationship. Parties appear to be independent.",
    }

    # --- Missing Data Extraction ---
    MISSING_DATA_EXTRACTION_RESPONSE = {
        "base_price": None,
        "currency": None,
        "invoice_date": None,
        "incoterm": None,
        "quantity": None,
        "unit": None,
        "detected_additions": {
            "transport_to_border": 0,
            "insurance": 0,
            "commissions": 0,
            "royalties": 0,
            "packaging": 0,
            "assists": 0,
        },
        "detected_deductions": {
            "transport_internal_eu": 0,
            "installation_costs": 0,
            "buying_commissions": 0,
            "eu_duties_taxes": 0,
        },
        "is_related_party": None,
        "manual_customs_value": None,
        "manual_method_details": None,
    }

    # --- Supporting Document Context (BatchValuator.extract_supporting_context) ---
    SUPPORTING_DOC_CONTEXT_RESPONSE = {
        "origin_certificates": [],
        "supplier_declarations": [],
        "shipping_route": "Origin port -> EU port",
        "material_specs": [],
        "technical_details": [],
        "intended_use_notes": [],
        "incoterm_mentioned": "FOB",
        "freight_to_eu_border": None,
        "freight_internal_eu": None,
        "freight_total": None,
        "freight_split_detected": False,
        "insurance_cost": None,
        "buyer_seller_related": False,
        "royalties_or_license_fees": None,
        "assists_or_tooling": None,
    }

    # --- OCR / Line Item Extraction ---
    OCR_EXTRACTION_RESPONSE = {
        "line_items": [
            {
                "line_number": 1,
                "description": "Mock product (no OCR in test mode)",
                "quantity": 10,
                "unit": "pcs",
                "unit_price": 100.0,
                "total_price": 1000.0,
                "currency": "EUR",
                "country_of_origin": "DE",
                "hs_code": None,
            }
        ],
        "invoice_total": 1000.0,
        "currency": "EUR",
        "invoice_date": "2024-01-15",
        "supplier": "Mock Supplier GmbH",
        "buyer": "Mock Buyer Ltd",
        "incoterm": "FOB",
    }

    # --- Context extraction (ContextEngine) ---
    CONTEXT_EXTRACTION_RESPONSE = {
        "relevant_sections": [],
        "chapter_notes": "No specific notes applicable.",
        "section_notes": "No specific notes applicable.",
        "legal_context": "Mock context for testing.",
    }

    def __init__(self, model: str = "mock"):
        self.model = model
        self.call_count = 0

    async def generate(
        self,
        prompt: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: Optional[list] = None,
    ) -> str:
        """Route to the correct mock response based on prompt content."""
        self.call_count += 1
        p = prompt.lower()

        # --- Classification ---
        if "classify the following item" in p or (
            "taric_code" in p and "invoice" not in p
        ):
            return self._match_classification(prompt)

        # --- Invoice analysis ---
        if "analyze" in p and "invoice" in p and "base_price" in p:
            return json.dumps(self.INVOICE_ANALYSIS_RESPONSE)

        # --- Relationship assessment ---
        if "related" in p and "is_related" in p:
            return json.dumps(self.RELATIONSHIP_ASSESSMENT_RESPONSE)

        # --- Missing data extraction ---
        if "missing" in p and "manual_customs_value" in p:
            return json.dumps(self.MISSING_DATA_EXTRACTION_RESPONSE)

        # --- Supporting document context (batch) ---
        if "supporting documents" in p and "origin_certificates" in p:
            return json.dumps(self.SUPPORTING_DOC_CONTEXT_RESPONSE)

        # --- OCR / line item extraction ---
        if "line_items" in p or ("extract" in p and "invoice" in p):
            return json.dumps(self.OCR_EXTRACTION_RESPONSE)

        # --- Context extraction (ContextEngine) ---
        if "legal_context" in p or "hs notes" in p or "chapter notes" in p:
            return json.dumps(self.CONTEXT_EXTRACTION_RESPONSE)

        # --- Origin ---
        if "origin" in p or "preferential" in p or "agreement" in p:
            return self._match_origin(prompt)

        # --- Clarification questions (free text, not JSON) ---
        if "clarif" in p or "missing fields" in p:
            return (
                "To complete the customs valuation, could you please confirm "
                "the freight cost to the EU border and the insurance amount? "
                "These are required to calculate the CIF customs value."
            )

        # --- Fallback: return a generic valid JSON so nothing hard-crashes ---
        return json.dumps({
            "mock": True,
            "message": "Mock response — no pattern matched.",
            "prompt_preview": prompt[:120],
        })

    def _match_classification(self, prompt: str) -> str:
        prompt_lower = prompt.lower()
        for pattern, response in self.CLASSIFICATION_RESPONSES.items():
            if re.search(pattern, prompt_lower):
                return json.dumps(response)
        # Generic fallback classification
        return json.dumps({
            "taric_code": "9999999999",
            "description": "Mock classification — unrecognised product",
            "confidence": "low",
            "confidence_reasoning": "Mock provider — no pattern matched.",
            "reasoning": "Using mock provider for testing.",
            "alternatives": [],
            "legal_notes_used": [],
            "needs_clarification": True,
            "clarification_question": "Can you provide more product details?",
            "best_guess_code": "9999999999",
            "best_guess_description": "Unclassified goods",
        })

    def _match_origin(self, prompt: str) -> str:
        prompt_lower = prompt.lower()
        for pattern, response in self.ORIGIN_RESPONSES.items():
            if re.search(pattern, prompt_lower):
                return json.dumps(response)
        return json.dumps({
            "qualifies": False,
            "agreement": "unknown",
            "confidence": "low",
            "explanation": "Mock provider — origin pattern not recognised.",
            "next_steps": ["Provide more details about country of manufacture."],
        })

    async def generate_with_image(
        self,
        prompt: str,
        image_base64: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        json_mode: bool = False,
    ) -> str:
        """Mock image-based classification — returns laptop by default."""
        self.call_count += 1
        return json.dumps({
            "taric_code": "8471300000",
            "description": "Portable automatic data-processing machines (mock vision)",
            "confidence": "high",
            "confidence_reasoning": "Visual identification (mock)",
            "reasoning": "Mock vision-based classification.",
            "alternatives": [],
            "legal_notes_used": [],
            "needs_clarification": False,
        })

    async def generate_json(
        self,
        prompt: str,
        system: Optional[str] = None,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> dict:
        raw = await self.generate(
            prompt=prompt,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=True,
        )
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"mock_error": "Invalid JSON in mock response", "raw": raw}

    def get_stats(self) -> dict:
        return {
            "calls_made": self.call_count,
            "estimated_cost_saved": round(self.call_count * 0.005, 4),
        }
