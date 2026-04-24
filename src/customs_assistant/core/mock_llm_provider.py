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
            "description": "Portable automatic data-processing machines, weighing not more than 10 kg, consisting of at least a central processing unit, a keyboard and a display",
            "confidence": "high",
            "confidence_reasoning": (
                "Product description unambiguously identifies a portable laptop computer. "
                "GIR 1 applies directly — heading 8471 covers ADP machines; subheading 8471.30 "
                "covers the portable variant (weight ≤ 10 kg with CPU, keyboard and display)."
            ),
            "reasoning": (
                "GIR 1 — Classification by heading terms:\n"
                "1. Section XVI / Chapter 84 covers machinery and mechanical appliances. "
                "Chapter 84 Note 5(A)(a) defines ADP machines as programmable machines capable "
                "of storing and processing instructions and data.\n"
                "2. Heading 8471 — Automatic data-processing machines and units thereof.\n"
                "3. Subheading 8471.30 — Portable ADP machines, weight ≤ 10 kg, comprising "
                "at least a CPU, a keyboard and a display.\n"
                "4. CN Code 8471.30.00 — No further CN subdivision applies to standard laptops.\n"
                "5. TARIC suffix 00 — No specific EU measures at 10-digit level.\n\n"
                "Conclusion: 8471.30.00.00 is the correct code under GIR 1."
            ),
            "alternatives": [
                {
                    "code": "8471410000",
                    "description": "Other automatic data-processing machines comprising in the same housing at least a central processing unit and an input and output unit",
                    "reason_rejected": "Subheading 8471.41 covers non-portable (desktop) configurations. The item is explicitly portable.",
                },
                {
                    "code": "8517620000",
                    "description": "Machines for the reception, conversion and transmission or regeneration of voice, images or other data",
                    "reason_rejected": "Heading 8517 applies to telecommunications equipment. GIR 3(a) gives precedence to 8471 as the more specific heading for computing machines.",
                },
            ],
            "legal_notes_used": [
                "Chapter 84 Note 5(A)(a)",
                "Chapter 84 Note 5(B)",
                "Section XVI Note 1",
                "CN Explanatory Notes to subheading 8471.30",
            ],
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
        r"uk|britain|united kingdom|gb\b": {
            "qualifies": True,
            "agreement": "uk_eu",
            "confidence": "high",
            "explanation": "Goods qualify under EU-UK Trade and Cooperation Agreement.",
            "rule_applied": "Wholly obtained (WO)",
            "required_evidence": ["EUR.1 movement certificate", "Invoice declaration"],
            "next_steps": ["Obtain EUR.1 or invoice declaration from exporter"],
        },
        r"switzerland|swiss|ch\b": {
            "qualifies": True,
            "agreement": "eu_switzerland",
            "confidence": "high",
            "explanation": "Goods qualify under EU-Switzerland Free Trade Agreement.",
            "rule_applied": "Wholly obtained (WO)",
            "required_evidence": ["EUR.1", "Invoice declaration"],
            "next_steps": ["Obtain EUR.1 from exporter"],
        },
        r"turkey|turkish|tr\b": {
            "qualifies": True,
            "agreement": "eu_turkey",
            "confidence": "high",
            "explanation": "Industrial goods qualify under EU-Turkey Customs Union (A.TR).",
            "rule_applied": "Free circulation (A.TR)",
            "required_evidence": ["A.TR movement certificate"],
            "next_steps": ["Obtain A.TR movement certificate from exporter"],
        },
        r"japan|japanese|\bjp\b": {
            "qualifies": True,
            "agreement": "eu_japan",
            "confidence": "high",
            "explanation": (
                "Goods qualify under the EU-Japan Economic Partnership Agreement (2019). "
                "The product-specific rule (Change of Chapter) is satisfied. "
                "A Statement on Origin is required (REX for shipments > €6,000)."
            ),
            "rule_applied": "Change of Chapter (CC) — Annex 3-B EU-Japan EPA",
            "required_evidence": [
                "Statement on Origin by REX registered exporter",
                "Statement on Origin (shipments ≤ €6,000)",
            ],
            "next_steps": ["Obtain Statement on Origin from registered exporter (REX)"],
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
        "origin_certificates": [
            {"country": "JP", "cert_type": "Statement on Origin (REX)", "details": "REX number JP-REX-2025-00142, covers all goods on invoice"},
        ],
        "supplier_declarations": [
            "Exporter declares goods originate in Japan under EU-Japan EPA (Annex 3-B)."
        ],
        "shipping_route": "Osaka, Japan → Rotterdam, Netherlands (ocean freight via MSC)",
        "material_specs": [
            {"product": "Laptop Computer", "material": "Aluminium chassis, lithium-ion battery, OLED display panel"},
            {"product": "Cotton T-shirts", "material": "100% organic cotton, ring-spun"},
        ],
        "technical_details": [
            "Laptops: Intel Core i5-1335U, 16 GB LPDDR5, 512 GB NVMe SSD, 15.6\" 1920×1080 IPS",
            "Power adapters: Input 100-240 V~, Output 20 V/3.25 A, USB-C PD 65 W",
        ],
        "intended_use_notes": ["Commercial resale to EU retailers"],
        "incoterm_mentioned": "FOB",
        "freight_to_eu_border": "420.00",
        "freight_internal_eu": None,
        "freight_total": "420.00",
        "freight_split_detected": False,
        "insurance_cost": "85.00",
        "buyer_seller_related": False,
        "royalties_or_license_fees": None,
        "assists_or_tooling": None,
    }

    # --- OCR / Line Item Extraction ---
    # NOTE: key is "items" (not "line_items") — matches data.get("items", []) in extract_items().
    # invoice_date must be DD-MM-YYYY for the parser in extract_items().
    OCR_EXTRACTION_RESPONSE = {
        "invoice_date": "15-01-2025",
        "items": [
            {
                "description": "Laptop Computer 15.6\" — Intel Core i5, 16 GB RAM, 512 GB SSD",
                "value": 8500.00,
                "currency": "EUR",
                "incoterm": "FOB",
                "origin_country": "JP",
            },
            {
                "description": "Frozen Boneless Beef Cuts, vacuum-packed, retail grade",
                "value": 6200.00,
                "currency": "EUR",
                "incoterm": "CIF",
                "origin_country": "AU",
            },
            {
                "description": "AC Power Adapter 65 W — laptop replacement part",
                "value": 500.00,
                "currency": "EUR",
                "incoterm": "EXW",
                "origin_country": "CN",
            },
            {
                "description": "Men's plain-woven cotton T-shirts, assorted colours",
                "value": 2400.00,
                "currency": "EUR",
                "incoterm": "FOB",
                "origin_country": "BD",
            },
        ],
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

        # --- Batch clarification question generation (free text, not JSON) ---
        if "customs classification question generation" in p or "key ambiguity" in p:
            return (
                "What is the specific material composition of this product "
                "and is it intended for industrial or consumer use?"
            )

        # --- Chat clarification questions (free text, not JSON) ---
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
        # Generic fallback — use the laptop showcase so the panel always renders
        return json.dumps({
            "taric_code": "8471300000",
            "description": "Portable automatic data-processing machines, weighing not more than 10 kg",
            "confidence": "medium",
            "confidence_reasoning": "Demo mode: showcase classification — exact product not matched, using representative example.",
            "reasoning": (
                "GIR 1 — Heading 8471 covers automatic data-processing machines. "
                "Subheading 8471.30 covers portable machines weighing ≤ 10 kg. "
                "(Demo mode: this result is illustrative.)"
            ),
            "alternatives": [
                {
                    "code": "8471410000",
                    "description": "ADP machines comprising CPU and I/O unit in same housing (desktop)",
                    "reason_rejected": "Applies to non-portable configurations only.",
                },
            ],
            "legal_notes_used": ["Chapter 84 Note 5(A)(a)", "Section XVI Note 1"],
            "needs_clarification": False,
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
