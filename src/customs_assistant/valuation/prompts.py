"""
Prompts for LLM-based valuation orchestration.
"""

INVOICE_ANALYSIS_PROMPT = """
You are an expert customs valuation specialist. Your task is to analyze the following commercial invoice text and extract structured data relevant for customs valuation.

Extract the following fields:
1. **Total Invoice Value** (base_price): The total amount to be paid.
2. **Currency**: The currency code (e.g., EUR, USD, GBP).
3. **Invoice Date**: The date of the invoice (YYYY-MM-DD).
4. **Incoterm**: The delivery term (e.g., CIF, FOB, EXW, DDP).
5. **Quantity & Unit**: Total quantity of goods and the unit of measure (e.g., 1000 pcs, 500 kg).
6. **Additions**: Any costs NOT included in the price that must be ADDED to the customs value (Article 71 UCC), such as:
    - Transport/Freight to the EU border (if not included)
    - Insurance (if not included)
    - Commissions (excluding buying commissions)
    - Royalties and license fees
    - Assists (materials/tools provided by buyer)
    - Packing costs
6. **Deductions**: Any costs INCLUDED in the price that can be DEDUCTED (Article 72 UCC), such as:
    - Transport costs after arrival in the EU
    - Construction/assembly/installation charges after importation
    - Import duties and taxes
    - Buying commissions
7. **Missing Data**: Identify critical fields that are missing or ambiguous (e.g., "Incoterm not specified", "freight costs unknown for FOB term").

**Relationship Check**: Look for any indication that the buyer and seller are RELATED parties (e.g., same parent company, branches).

Return the output in the following JSON format:
{{
    "base_price": number or null,
    "currency": "string" or null,
    "invoice_date": "YYYY-MM-DD" or null,
    "incoterm": "string" or null,
    "quantity": number or null,
    "unit": "string" or null,
    "detected_additions": {{
        "transport_to_border": number,
        "insurance": number,
        "commissions": number,
        "royalties": number,
        "packaging": number
    }},
    "detected_deductions": {{
        "transport_internal_eu": number,
        "installation_costs": number,
        "buying_commissions": number,
        "eu_duties_taxes": number
    }},
    "is_related_party": boolean,
    "line_items": [
        {{
            "description": "string",
            "quantity": number or null,
            "unit_price": number or null,
            "total_amount": number or null
        }}
    ],
    "missing_fields": ["list", "of", "missing", "critical", "fields"]
}}

Invoice Text:
{invoice_text}
"""

CLARIFICATION_PROMPT = """
You are a helpful customs assistant. The user has provided an invoice for customs valuation, but some critical information is missing or unclear.

Your task is to generate polite, professional, and specific clarifying questions to gather this missing information. Explain WHY the information is needed for accurate tax calculation.

Missing Fields/Issues: {missing_fields}
Current Context: {context_summary}

Generate 1-3 clear questions. If possible, bundle them into a single coherent request.
Example: "I noticed the invoice lists FOB terms. To calculate the customs value, I need to know the cost of freight and insurance to the EU border. Do you have these figures?"
"""

RELATIONSHIP_ASSESSMENT_PROMPT = """
You are analyzing a potential related-party transaction for customs valuation purposes.
Under Article 70(3)(d) of the UCC, the transaction value method cannot be used if the buyer and seller are related AND that relationship influenced the price.

Review the user's explanation about their relationship with the seller and determine if the Transaction Value method (Method 1) is applicable.

User's Explanation: "{user_response}"

Return JSON:
{{
    "is_related": boolean,
    "influence_on_price": boolean,
    "method_1_applicable": boolean,
    "reasoning": "string explanation"
}}
"""

MISSING_DATA_EXTRACTION_PROMPT = """
You are a customs valuation expert. The user is providing missing information to complete a valuation assessment.

Your task is to extract the following fields from the user's response if present:
- Base Price (Total Invoice Value)
- Currency
- Invoice Date
- Incoterm
- Quantity & Unit
- Additions (freight, insurance, royalties, assists, packing, etc.)
- Deductions (internal EU transport, installation, duties, buying commissions)
- Relationship status (buyer/seller related?)
- Manual customs value (if provided as a direct override)
- Manual method details (reasoning for manual value)

User Response: "{user_response}"

Return the data in this JSON format:
{{
    "base_price": number or null,
    "currency": "string" or null,
    "invoice_date": "YYYY-MM-DD" or null,
    "incoterm": "string" or null,
    "quantity": number or null,
    "unit": "string" or null,
    "detected_additions": {{
        "transport_to_border": number,
        "insurance": number,
        "commissions": number,
        "royalties": number,
        "packaging": number,
        "assists": number
    }},
    "detected_deductions": {{
        "transport_internal_eu": number,
        "installation_costs": number,
        "buying_commissions": number,
        "eu_duties_taxes": number
    }},
    "is_related_party": boolean or null,
    "manual_customs_value": number or null,
    "manual_method_details": "string" or null
}}

Only include fields that are explicitly mentioned or clarified in the user's response. For fields not mentioned, return null (or empty dict/list).
"""
