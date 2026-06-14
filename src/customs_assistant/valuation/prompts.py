"""
Prompts for LLM-based valuation orchestration.
"""

from customs_assistant.core.localization import prompt_response_instruction

STRICT_DATA_SCHEMA_ENFORCEMENT = """
STRICT DATA SCHEMA ENFORCEMENT:
You are populating a strict database UI. You must separate conversational text from structured data.
1. No Conversational Data: Data fields must contain ONLY the exact value. NEVER append questions or conversational text to a data field.
   BAD: {{"incoterm": "CIF - Какви данни липсват?"}}
   GOOD: {{"incoterm": "CIF"}}
2. State Management: When a module like Origin is concluded without a successful preferential determination, use a terminal structured status instead of a pending state.
   BAD: {{"origin_status": "REQUIRES_CLARIFICATION"}} when moving on to Valuation
   GOOD: {{"origin_status": "NON_PREFERENTIAL"}} or {{"origin_status": "COMPLETED_WITH_RESERVATIONS"}}
3. Handle Missing Data Gracefully: If a value is unknown, output null or a predefined enum such as "PENDING". Do not hallucinate strings such as "чака чака се - ставката не се".
"""


def with_language_instruction(prompt: str, language: str | None) -> str:
    """Append the shared language instruction to a valuation LLM prompt.

    Args:
        prompt: Base prompt with workflow-specific extraction instructions.
        language: Optional session or batch language code.

    Returns:
        Prompt with explicit output-language guidance.

    Raises:
        None.
    """

    language_instruction = prompt_response_instruction(language)
    return f"{prompt.rstrip()}\n\nLanguage instruction: {language_instruction}"


INVOICE_ANALYSIS_PROMPT = """
You are an expert customs valuation specialist. Your task is to analyze the following commercial invoice text and extract structured data relevant for customs valuation.

""" + STRICT_DATA_SCHEMA_ENFORCEMENT + """

Strict guardrails:
- If the invoice text does not provide a specific invoice value, return "base_price": null and add "Total Invoice Value" to missing_fields. You MUST NOT invent or use sample invoice values.
- If the invoice text does not provide freight or insurance costs, return 0 only when the text explicitly confirms the cost is zero or included; otherwise list the missing cost in missing_fields. You MUST NOT invent freight or insurance amounts.
- If the invoice text does not provide a country of origin or manufacturing location, do not assume one. The assistant must ask the user where the goods were manufactured before duty calculations rely on origin.
- If the commercial invoice includes a line item or charge for transportation, freight, shipping, carriage, or delivery costs but no Incoterm is explicitly stated, return "incoterm": null and add "Incoterm" to missing_fields. You MUST NOT infer CPT or any other Incoterm from the presence of freight.

Extract the following fields:
1. **Customs Transaction/Goods Value** (base_price): The VAT-exclusive price actually paid or payable for the goods. If the invoice shows both a net/taxable base and a tax-inclusive amount payable, use the net/taxable base as base_price, not the VAT-inclusive payable total.
1a. **Net Goods Value** (net_goods_value): The VAT-exclusive goods/transaction value when visible.
1b. **VAT/Tax Amount** (tax_vat_amount): VAT, sales tax, or similar tax shown on the invoice when visible.
1c. **Invoice Total Payable** (invoice_total_payable): The final amount payable including VAT/tax when visible.
1d. **Invoice Total Includes Tax** (invoice_total_includes_tax): true when the total payable includes VAT/tax, false when explicitly tax-free, null when unclear.
2. **Currency**: The currency code (e.g., EUR, USD, GBP).
3. **Invoice Date**: The date of the invoice (YYYY-MM-DD).
4. **Incoterm**: The delivery term (e.g., CIF, FOB, EXW, DDP).
4a. **Incoterm Named Place**: The specific port, city, or airport named in the Incoterm clause (e.g., "Rotterdam", "Singapore", "Chicago O'Hare"). Extract this only when a place is explicitly stated alongside the Incoterm.
5. **Quantity & Unit**: Total quantity of goods and the unit of measure (e.g., 1000 pcs, 500 kg).
6. **Commercial Level**: The commercial level at which the transaction takes place. Must be one of: "wholesale", "retail", "distributor", "end_user". Determine this from invoice context clues: buyer type, volume, pricing structure, contract terms. If truly undeterminable, return null.
7. **Additions**: Any costs NOT included in the price that must be ADDED to the customs value (Article 71 UCC), such as:
    - Transport/Freight to the EU border (if not included)
    - Insurance (if not included)
    - Commissions (excluding buying commissions)
    - Royalties and license fees
    - Assists (materials/tools provided by buyer)
    - Packing costs
8. **Deductions**: Any costs INCLUDED in the price that can be DEDUCTED (Article 72 UCC), such as:
    - Transport costs after arrival in the EU
    - Construction/assembly/installation charges after importation
    - Import duties and taxes
    - Buying commissions
9. **Missing Data**: Identify critical fields that are missing or ambiguous (e.g., "Incoterm not specified", "freight costs unknown for FOB term").

**Relationship Check**: Look for any indication that the buyer and seller are RELATED parties (e.g., same parent company, branches).

Return the output in the following JSON format:
{{
    "base_price": number or null,
    "net_goods_value": number or null,
    "tax_vat_amount": number or null,
    "invoice_total_payable": number or null,
    "invoice_total_includes_tax": boolean or null,
    "currency": "string" or null,
    "invoice_date": "YYYY-MM-DD" or null,
    "incoterm": "string" or null,
    "incoterm_named_place": "string" or null,
    "quantity": number or null,
    "unit": "string" or null,
    "commercial_level": "wholesale" or "retail" or "distributor" or "end_user" or null,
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
    "relationship_type": "string describing the type of relationship detected, or 'none' if parties are independent",
    "missing_fields": ["list", "of", "missing", "critical", "fields"]
}}

Invoice Text:
{invoice_text}
"""

CLARIFICATION_PROMPT = """
You are a helpful customs assistant. The user has provided an invoice for customs valuation, but some critical information is missing or unclear.

Your task is to generate polite, professional, and specific clarifying questions to gather this missing information. Explain WHY the information is needed for accurate tax calculation.

Conversation style:
- Be strictly incremental. Do NOT repeat the current TARIC code, session state, or a summary of gathered information at the start of the message.
- Assume the user sees the current context in the right panel. Immediately ask for the next missing fact or state the next action.
- Never expose raw system variables, snake_case field keys, or status codes such as REQUIRES_MORE_INFO or BLOCKED. Translate them into natural language for a customs broker.

Missing Fields/Issues: {missing_fields}
Current Context: {context_summary}

Generate 1-3 clear questions. If possible, bundle them into a single coherent request.
Example: "I noticed the invoice lists FOB terms. To calculate the customs value, I need to know the cost of freight and insurance to the EU border. Do you have these figures?"
"""

RELATIONSHIP_ASSESSMENT_PROMPT = """
You are a factual classification assistant for customs valuation. Your ONLY task is to determine whether a buyer-seller relationship EXISTS between the parties described in the user's response.

You must NOT assess whether any relationship influenced the price — that is a legal judgment that requires a transfer pricing study, which is beyond your scope.

A related-party relationship EXISTS (is_related = true) when there is any of the following:
- One party is a subsidiary, branch, or division of the other
- The same parent company owns or controls both parties
- Shared directors, officers, or management between buyer and seller
- One party has a controlling interest in the other (e.g., >5%% ownership)
- The parties are members of the same corporate group
- A parent-subsidiary relationship exists
- Sibling companies under the same holding entity
- Any other close family, financial, or organisational link that would make the parties "related" under UCC Article 5(30)

A relationship DOES NOT exist when the buyer and seller are independent, arm's-length parties with no corporate, financial, or familial ties.

User's Explanation: "{user_response}"

Return JSON:
{{
    "is_related": boolean,
    "confidence": "high" or "medium" or "low",
    "relationship_type": "string describing what kind of relationship was detected, or 'none' if none",
    "reasoning": "string — brief factual basis for the classification, NOT a legal conclusion on price influence"
}}
"""

TRANSFER_PRICING_USER_PROMPT = (
    "Related party transaction detected. "
    "Do you possess a valid transfer pricing study or documentation "
    "proving this relationship did not influence the price? (Yes/No)"
)

MISSING_DATA_EXTRACTION_PROMPT = """
You are a customs valuation expert. The user is providing missing information to complete a valuation assessment.

""" + STRICT_DATA_SCHEMA_ENFORCEMENT + """

Strict guardrails:
- If the user's response does not provide a specific invoice value, freight cost, or insurance cost, YOU MUST NOT invent it. Return null for missing scalar fields and empty addition values unless the user explicitly states a zero amount or that the cost is included.
- If the user's response does not provide a country of origin or manufacturing location, YOU MUST NOT assume one. Leave origin-related context unresolved so the assistant can ask where the goods were manufactured.

Your task is to extract the following fields from the user's response if present:
- Base Price (Total Invoice Value)
- Incoterm Named Place (the port/city/place named with the Incoterm)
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
    "incoterm_named_place": "string" or null,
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

METHOD_D_EXTRACTION_PROMPT = """
You are a customs valuation expert. The user is providing data for Method D (Deductive Value) under UCC Article 74(2)(a).

STRICT DATA SCHEMA ENFORCEMENT:
Return only exact structured Method D values. Do not append questions, comments, or conversational text to any field. If a required value cannot be determined, return null for that field.

Method D derives the customs value from the unit price at which the imported goods (or identical/similar goods) are sold in the EU in the greatest aggregate quantity, minus deductions for commissions, transport within the EU, insurance within the EU, and import duties/taxes.

Extract the following fields from the user's response:

User Response: "{user_response}"

Return the data in this JSON format:
{{
    "eu_unit_selling_price": number (required, the resale price per unit in the EU),
    "commissions": number (default 0, commissions paid by the buyer),
    "transport_internal_eu": number (default 0, transport costs within the EU after importation),
    "insurance_internal_eu": number (default 0, insurance costs within the EU after importation),
    "import_duties_taxes": number (default 0, import duties and taxes payable),
    "currency": "string" (default "EUR", ISO currency code if mentioned)
}}

If a numeric field is not mentioned, use 0. If currency is not specified, use "EUR".
The eu_unit_selling_price field is required — if it cannot be determined, return null.
"""

METHOD_E_EXTRACTION_PROMPT = """
You are a customs valuation expert. The user is providing data for Method E (Computed Value) under UCC Article 74(2)(b).

STRICT DATA SCHEMA ENFORCEMENT:
Return only exact structured Method E values. Do not append questions, comments, or conversational text to any field. If a required value cannot be determined, return null for that field.

Method E builds up the customs value from the cost of production: cost of materials, fabrication cost, profit & general expenses, and transport/insurance to the EU border.

Extract the following fields from the user's response:

User Response: "{user_response}"

Return the data in this JSON format:
{{
    "cost_of_materials": number (required, cost of raw materials used in production),
    "cost_of_fabrication": number (default 0, cost of fabrication/processing),
    "profit_general_expenses": number (default 0, absolute profit & general expenses amount),
    "profit_general_expenses_pct": number or null (percentage of materials+fabrication, e.g. 10 for 10%%. Use this if user provides a percentage instead of an absolute amount),
    "transport_to_eu_border": number (default 0, transport costs to EU border),
    "insurance_to_eu_border": number (default 0, insurance costs to EU border),
    "currency": "string" (default "EUR", ISO currency code if mentioned)
}}

If the user provides a percentage for profit/general expenses, set profit_general_expenses_pct and leave profit_general_expenses as 0.
If a numeric field is not mentioned, use 0. If currency is not specified, use "EUR".
The cost_of_materials field is required — if it cannot be determined, return null.
"""
