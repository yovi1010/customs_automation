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
        r"steel|rebar|reinforcing bar|concrete steel": {
            "taric_code": "7214200000",
            "description": "Bars and rods, hot-rolled, of iron or non-alloy steel, containing indentations, ribs, grooves or other deformations produced during the rolling process (concrete reinforcing bars)",
            "confidence": "high",
            "confidence_reasoning": (
                "Product description clearly identifies hot-rolled steel reinforcing bars (rebar). "
                "GIR 1 — heading 7214 covers hot-rolled bars of iron/steel. Subheading 7214.20 "
                "covers bars with indentations/ribs/grooves. Regulatory warning: ADD/CVD may apply for CN-origin steel."
            ),
            "reasoning": (
                "GIR 1:\n"
                "1. Chapter 72 covers iron and steel products.\n"
                "2. Heading 7214 — Hot-rolled bars of iron/steel, containing indentations etc.\n"
                "3. Subheading 7214.20 — With indentations, ribs, grooves (rebar).\n"
                "4. TARIC 7214.20.00.00 — No further CN subdivision.\n\n"
                "WARNING: Anti-dumping and countervailing duties likely apply to Chinese-origin steel. "
                "Check EU Regulation 2016/1319 as amended."
            ),
            "alternatives": [
                {
                    "code": "7213910000",
                    "description": "Hot-rolled wire rod of circular cross-section, diameter < 14mm",
                    "reason_rejected": "Wire rod (< 14mm diameter) falls under 7213. This product is rebar (>= 14mm).",
                },
            ],
            "legal_notes_used": ["Chapter 72 Note 1(m)", "Regulation (EU) 2016/1319 (ADD/CVD)"],
            "needs_clarification": False,
        },
        r"wine|cabernet|chardonnay|sparkling": {
            "taric_code": "2204217800",
            "description": "Wine of fresh grapes, in containers of ≤ 2 litres (excluding sparkling)",
            "confidence": "high",
            "confidence_reasoning": (
                "Bottled grape wine (750ml, still or semi-sparkling) falls under heading 2204. "
                "Subheading 2204.21 covers wine in containers ≤ 2 litres. "
                "EU-Chile FTA provides 0% preferential duty with proof of origin."
            ),
            "reasoning": (
                "GIR 1:\n"
                "1. Chapter 22 covers beverages, spirits and vinegar.\n"
                "2. Heading 2204 — Wine of fresh grapes.\n"
                "3. Subheading 2204.21 — In containers of ≤ 2 litres.\n"
                "4. CN Code depends on alcohol content and type.\n\n"
                "EU-Chile Association Agreement: 0% preferential duty applies with valid proof of origin "
                "(EUR.1 or registered exporter statement)."
            ),
            "alternatives": [
                {
                    "code": "2204100000",
                    "description": "Sparkling wine of fresh grapes",
                    "reason_rejected": "Only applies if the product is genuinely sparkling (>3 bar CO2).",
                },
            ],
            "legal_notes_used": ["Chapter 22 Note 1", "EU-Chile AA Annex II"],
            "needs_clarification": False,
        },
        r"t-shirt|tshirt|knitted cotton|textile|garment": {
            "taric_code": "6109100000",
            "description": "T-shirts, singlets and other vests, knitted, of cotton",
            "confidence": "high",
            "confidence_reasoning": (
                "Product is clearly a knitted cotton T-shirt. GIR 1 — heading 6109 covers "
                "knitted T-shirts. EBA (Everything But Arms) provides duty-free access for "
                "Bangladesh-origin goods in chapter 61."
            ),
            "reasoning": (
                "GIR 1:\n"
                "1. Chapter 61 covers knitted articles of apparel.\n"
                "2. Heading 6109 — T-shirts, singlets and other vests, knitted.\n"
                "3. Subheading 6109.10 — Of cotton.\n\n"
                "Origin: EBA scheme grants duty-free access for BD-origin textiles. "
                "Double transformation rule: yarn must originate in BD or EU, and "
                "knitting/dyeing must occur in BD."
            ),
            "alternatives": [],
            "legal_notes_used": ["Chapter 61 Note 1", "EBA Regulation (EU) 2021/771"],
            "needs_clarification": False,
        },
        r"battery|lithium-ion|battery pack": {
            "taric_code": "8507600000",
            "description": "Lithium-ion batteries, of a kind used as the primary source of electrical power for electrically powered vehicles",
            "confidence": "medium",
            "confidence_reasoning": (
                "Product description mentions lithium-ion battery pack for electric bicycle. "
                "Heading 8507 covers electric accumulators. Subheading 8507.60 covers Li-ion. "
                "However, GIR 3(b) may apply — if specifically designed for e-bikes, heading 8711 "
                "parts classification could be argued. Classification depends on intended use."
            ),
            "reasoning": (
                "GIR 1 — heading 8507 covers electric accumulators.\n"
                "GIR 3(b) analysis: If the battery is presented as a stand-alone accumulator (not "
                "specifically designed as a part of an e-bike), 8507.60 applies.\n"
                "If sold as a dedicated replacement part for e-bikes of 8711, GIR 3(b) may reclassify "
                "under heading 8711 as parts.\n\n"
                "NEEDS CLARIFICATION: Is this a general-purpose Li-ion battery or a dedicated e-bike component?"
            ),
            "alternatives": [
                {
                    "code": "8711900000",
                    "description": "Parts and accessories of electric cycles (e-bikes)",
                    "reason_rejected": "Only applies if the battery is a dedicated e-bike part. Generic Li-ion batteries fall under 8507.",
                },
            ],
            "legal_notes_used": ["Chapter 85 Note 5", "Chapter 87 Note 2", "GIR 3(b)"],
            "needs_clarification": True,
            "clarification_question": "Is this battery specifically designed for electric bicycles, or is it a general-purpose lithium-ion battery pack?",
            "clarification_reason": "Classification depends on whether the battery is a dedicated e-bike part or a general accumulator.",
            "best_guess_code": "8507600000",
            "best_guess_description": "Lithium-ion accumulators (standalone)",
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
        r"chile|chilean|cl\b": {
            "qualifies": True,
            "agreement": "eu_chile",
            "confidence": "high",
            "explanation": (
                "Goods qualify under the EU-Chile Association Agreement. "
                "Wine (ch.22), textiles (ch.61/62), and most industrial goods receive 0% "
                "preferential duty with a valid EUR.1 or registered exporter statement."
            ),
            "rule_applied": "Wholly obtained (WO) or Change of Chapter (CC)",
            "required_evidence": ["EUR.1 movement certificate", "Invoice declaration (REX)"],
            "next_steps": ["Obtain EUR.1 or invoice declaration from exporter"],
        },
        r"bangladesh|bangladeshi|bd\b": {
            "qualifies": True,
            "agreement": "eba",
            "confidence": "high",
            "explanation": (
                "Goods qualify under the EBA (Everything But Arms) scheme for LDCs. "
                "Bangladesh-origin textiles (ch.61/62) receive duty-free access. "
                "Double transformation rule applies: yarn must originate in BD or EU, "
                "and knitting/dyeing must occur in BD."
            ),
            "rule_applied": "Double transformation — EBA Regulation (EU) 2021/771",
            "required_evidence": [
                "Origin declaration (registered exporter, REX number)",
                "Proof of fabric origin (supplier declarations)",
            ],
            "next_steps": [
                "Confirm yarn origin meets double transformation rule",
                "Obtain REX number from Bangladeshi exporter",
            ],
        },
        r"china|chinese|cn\b": {
            "qualifies": False,
            "agreement": "none",
            "confidence": "high",
            "explanation": (
                "No preferential trade agreement between the EU and China applies to this product. "
                "MFN (Most Favoured Nation) duty rates apply. "
                "WARNING: Anti-dumping/countervailing duties may apply to certain Chinese products "
                "(steel, aluminium, batteries, etc.)."
            ),
            "rule_applied": "MFN duty rate applies — no preference available",
            "required_evidence": [],
            "next_steps": [
                "Check for applicable ADD/CVD measures on the TARIC database",
                "Confirm correct CN code and duty rate",
            ],
        },
        r"brazil|brazilian|br\b": {
            "qualifies": False,
            "agreement": "none",
            "confidence": "high",
            "explanation": (
                "Brazil is GSP-graduated for chapter 02 (meat). No preferential tariff applies. "
                "MFN duty applies, which for frozen boneless beef is a specific rate (EUR/kg). "
                "Check for any sanitary/phytosanitary import conditions."
            ),
            "rule_applied": "GSP graduated (Chapter 02) — MFN rate applies",
            "required_evidence": ["Veterinary certificate", "Catch certificate (if applicable)"],
            "next_steps": [
                "Confirm MFN duty rate for specific HS code",
                "Verify SPS import conditions for Brazilian beef",
            ],
        },
    }

    # --- Invoice Analysis (ValuationOrchestrator.analyze_invoice) ---
    INVOICE_ANALYSIS_RESPONSE = {
        "base_price": None,
        "currency": None,
        "invoice_date": None,
        "incoterm": None,
        "quantity": None,
        "unit": None,
        "detected_additions": {
            "transport_to_border": None,
            "insurance": None,
            "commissions": None,
            "royalties": None,
            "packaging": None,
        },
        "detected_deductions": {
            "transport_internal_eu": None,
            "installation_costs": None,
            "buying_commissions": None,
            "eu_duties_taxes": None,
        },
        "is_related_party": None,
        "relationship_type": None,
        "missing_fields": ["Total Invoice Value", "Currency", "Invoice Date"],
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
            "transport_to_border": None,
            "insurance": None,
            "commissions": None,
            "royalties": None,
            "packaging": None,
            "assists": None,
        },
        "detected_deductions": {
            "transport_internal_eu": None,
            "installation_costs": None,
            "buying_commissions": None,
            "eu_duties_taxes": None,
        },
        "is_related_party": None,
        "manual_customs_value": None,
        "manual_method_details": None,
    }

    # --- Supporting Document Context (BatchValuator.extract_supporting_context) ---
    SUPPORTING_DOC_CONTEXT_RESPONSE = {
        "origin_certificates": [],
        "supplier_declarations": [],
        "shipping_route": None,
        "material_specs": [],
        "technical_details": [],
        "intended_use_notes": [],
        "incoterm_mentioned": None,
        "freight_to_eu_border": None,
        "freight_internal_eu": None,
        "freight_total": None,
        "freight_split_detected": False,
        "insurance_cost": None,
        "buyer_seller_related": None,
        "royalties_or_license_fees": None,
        "assists_or_tooling": None,
    }

    # --- OCR / Line Item Extraction ---
    # NOTE: key is "items" (not "line_items") — matches data.get("items", []) in extract_items().
    # When present, invoice_date must be DD-MM-YYYY for the parser in extract_items().
    OCR_EXTRACTION_RESPONSE = {
        "invoice_date": None,
        "items": [],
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

    @staticmethod
    def _extract_prompt_section(prompt: str, marker: str) -> str:
        """Return the user-supplied part of a valuation extraction prompt."""
        match = re.search(
            rf"{re.escape(marker)}\s*(?P<section>.*)",
            prompt,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not match:
            return prompt
        section = match.group("section").strip()
        for delimiter in ("\n\nReturn", "\nReturn"):
            if delimiter in section:
                section = section.split(delimiter, 1)[0].strip()
        return section.strip().strip('"')

    @staticmethod
    def _extract_money_value(text: str) -> float | None:
        """Extract an explicit money amount only when a currency signal is present."""
        money_match = re.search(
            r"(?:€|\$|£)\s*(?P<symbol_amount>\d[\d,]*(?:\.\d+)?)"
            r"|(?P<code_amount>\d[\d,]*(?:\.\d+)?)\s*"
            r"(?P<currency>EUR|USD|GBP|JPY|BGN|CHF)\b",
            text,
            flags=re.IGNORECASE,
        )
        if not money_match:
            return None
        amount = money_match.group("symbol_amount") or money_match.group("code_amount")
        return float(amount.replace(",", ""))

    @staticmethod
    def _extract_currency(text: str) -> str | None:
        """Extract an explicit ISO currency or currency-symbol equivalent."""
        code_match = re.search(r"\b(EUR|USD|GBP|JPY|BGN|CHF)\b", text, flags=re.IGNORECASE)
        if code_match:
            return code_match.group(1).upper()
        if "€" in text:
            return "EUR"
        if "$" in text:
            return "USD"
        if "£" in text:
            return "GBP"
        return None

    @staticmethod
    def _extract_date(text: str) -> str | None:
        """Extract a simple ISO or European-style invoice date."""
        iso_match = re.search(r"\b\d{4}-\d{2}-\d{2}\b", text)
        if iso_match:
            return iso_match.group(0)
        eu_match = re.search(r"\b\d{2}[/-]\d{2}[/-]\d{4}\b", text)
        if eu_match:
            return eu_match.group(0)
        return None

    @staticmethod
    def _extract_incoterm(text: str) -> str | None:
        """Extract an explicitly mentioned Incoterm."""
        match = re.search(r"\b(EXW|FCA|FAS|FOB|CFR|CIF|CPT|CIP|DAP|DPU|DDP)\b", text, flags=re.IGNORECASE)
        return match.group(1).upper() if match else None

    @staticmethod
    def _extract_named_cost(text: str, label: str) -> float | None:
        """Extract a named valuation cost only when the label and amount appear together."""
        match = re.search(
            rf"\b{label}\b[^€$£\d]*(?:€|\$|£)?\s*(?P<amount>\d[\d,]*(?:\.\d+)?)",
            text,
            flags=re.IGNORECASE,
        )
        if not match:
            return None
        return float(match.group("amount").replace(",", ""))

    def _invoice_analysis_from_prompt(self, prompt: str) -> dict:
        """Build invoice analysis without inventing missing financial facts."""
        text = self._extract_prompt_section(prompt, "Invoice Text:")
        base_price = self._extract_money_value(text)
        currency = self._extract_currency(text)
        invoice_date = self._extract_date(text)
        incoterm = self._extract_incoterm(text)
        freight = self._extract_named_cost(text, "freight")
        insurance = self._extract_named_cost(text, "insurance")

        missing_fields: list[str] = []
        if base_price is None:
            missing_fields.append("Total Invoice Value")
        if currency is None:
            missing_fields.append("Currency")
        if invoice_date is None:
            missing_fields.append("Invoice Date")
        if incoterm is None:
            missing_fields.append("Incoterm")
        if incoterm in {"EXW", "FCA", "FAS", "FOB"} and freight is None:
            missing_fields.append("Freight Cost")
        if incoterm in {"EXW", "FCA", "FAS", "FOB", "CFR", "CPT", "DAP", "DPU"} and insurance is None:
            missing_fields.append("Insurance Cost")

        response = dict(self.INVOICE_ANALYSIS_RESPONSE)
        response.update(
            {
                "base_price": base_price,
                "currency": currency,
                "invoice_date": invoice_date,
                "incoterm": incoterm,
                "detected_additions": {
                    "transport_to_border": freight,
                    "insurance": insurance,
                    "commissions": None,
                    "royalties": None,
                    "packaging": None,
                },
                "missing_fields": missing_fields,
            }
        )
        return response

    def _missing_data_from_prompt(self, prompt: str) -> dict:
        """Extract user-provided missing valuation data conservatively."""
        text = self._extract_prompt_section(prompt, "User Response:")
        base_price = self._extract_money_value(text)
        freight = self._extract_named_cost(text, "freight")
        insurance = self._extract_named_cost(text, "insurance")
        response = dict(self.MISSING_DATA_EXTRACTION_RESPONSE)
        response.update(
            {
                "base_price": base_price,
                "currency": self._extract_currency(text),
                "invoice_date": self._extract_date(text),
                "incoterm": self._extract_incoterm(text),
                "detected_additions": {
                    "transport_to_border": freight,
                    "insurance": insurance,
                    "commissions": None,
                    "royalties": None,
                    "packaging": None,
                    "assists": None,
                },
            }
        )
        return response

    async def generate(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 4096,
        json_mode: bool = False,
        tools: list | None = None,
    ) -> str:
        """Route to the correct mock response based on prompt content."""
        self.call_count += 1
        p = prompt.lower()

        # --- Document triage (batch document intelligence) ---
        if "classify this ocr page or document" in p and "document_type" in p:
            return self._match_document_triage(prompt)

        # --- Semantic packet review (batch document intelligence) ---
        if "semantic packet" in p and "return json issues only" in p:
            return self._match_semantic_packet_review(prompt)

        # --- Classification ---
        if "classify the following item" in p or (
            "taric_code" in p and "invoice" not in p
        ):
            return self._match_classification(prompt)

        # --- Invoice analysis ---
        if "analyze" in p and "invoice" in p and "base_price" in p:
            return json.dumps(self._invoice_analysis_from_prompt(prompt))

        # --- Missing data extraction ---
        if "missing" in p and "manual_customs_value" in p:
            return json.dumps(self._missing_data_from_prompt(prompt))

        # --- Relationship assessment ---
        if "related" in p and "is_related" in p:
            return json.dumps(self.RELATIONSHIP_ASSESSMENT_RESPONSE)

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
                "To complete the customs valuation, please provide the invoice value, "
                "currency, invoice date, freight cost to the EU border, and insurance "
                "amount if they are not already included."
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

    def _match_document_triage(self, prompt: str) -> str:
        prompt_lower = prompt.lower()
        if any(
            signal in prompt_lower
            for signal in (
                "original invoice",
                "commercial invoice",
                "invoice number",
                "invoice total",
                "rechnung",
            )
        ):
            return json.dumps(
                {
                    "document_type": "commercial_invoice",
                    "role": "primary_goods_invoice",
                    "confidence": 0.9,
                    "evidence_snippets": ["invoice heading or invoice metadata"],
                    "missing_signals": [],
                    "recommended_extraction_profile": "invoice",
                    "needs_human_review": False,
                    "rationale": "Mock triage matched invoice document signals.",
                }
            )
        if any(
            signal in prompt_lower
            for signal in ("bill of lading", "port of loading", "port of discharge")
        ):
            return json.dumps(
                {
                    "document_type": "bill_of_lading",
                    "role": "supporting_transport",
                    "confidence": 0.88,
                    "evidence_snippets": ["transport document signals"],
                    "missing_signals": [],
                    "recommended_extraction_profile": "transport",
                    "needs_human_review": False,
                    "rationale": "Mock triage matched bill of lading signals.",
                }
            )
        if "packing list" in prompt_lower:
            return json.dumps(
                {
                    "document_type": "packing_list",
                    "role": "supporting_packing",
                    "confidence": 0.84,
                    "evidence_snippets": ["packing list"],
                    "missing_signals": [],
                    "recommended_extraction_profile": "packing",
                    "needs_human_review": False,
                    "rationale": "Mock triage matched packing list signals.",
                }
            )
        return json.dumps(
            {
                "document_type": "unknown",
                "role": "unknown",
                "confidence": 0.45,
                "evidence_snippets": [],
                "missing_signals": ["document_family_signals"],
                "recommended_extraction_profile": "generic",
                "needs_human_review": True,
                "rationale": "Mock triage did not match known document signals.",
            }
        )

    def _match_semantic_packet_review(self, prompt: str) -> str:
        """Return deterministic semantic packet-review mock issues."""

        prompt_lower = prompt.lower()
        if (
            "finished electric control module" not in prompt_lower
            or "loose resistors" not in prompt_lower
        ):
            return json.dumps({"issues": []})

        return json.dumps(
            {
                "issues": [
                    {
                        "issue_id": "semantic_goods_conflict:finished_good_vs_bom_components",
                        "severity": "review_required",
                        "issue_type": "semantic_goods_conflict",
                        "field_keys": ["goods.description", "bom.components"],
                        "affected_documents": [
                            "synthetic_invoice.pdf",
                            "synthetic_bill_of_materials.pdf",
                        ],
                        "affected_lines": ["goods-001"],
                        "source_references": [
                            {
                                "source_document": "synthetic_invoice.pdf",
                                "page_range": [1],
                                "field_key": "goods.description",
                                "line_id": "goods-001",
                            },
                            {
                                "source_document": "synthetic_bill_of_materials.pdf",
                                "page_range": [1],
                                "field_key": "bom.components",
                                "line_id": "goods-001",
                            },
                        ],
                        "evidence_snippets": [
                            "Invoice goods describe a finished electric control module.",
                            "BOM support describes loose resistors and capacitors.",
                        ],
                        "explanation": (
                            "The primary goods line appears to describe a finished good, "
                            "while the supporting BOM evidence describes loose components."
                        ),
                        "suggested_action": (
                            "Ask the reviewer to confirm whether the shipment is finished "
                            "modules or component parts before downstream review."
                        ),
                    }
                ]
            }
        )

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
        system: str | None = None,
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
        system: str | None = None,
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
