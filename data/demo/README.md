# Demo Seed Dataset

This directory contains realistic, varied example invoices for demonstrating the Customs Assistant platform. Each scenario has two artifacts:

- **`.pdf`** — Printable commercial invoice PDF. These are the uploadable artefacts for the demo, exercising the OCR/PDF ingestion pipeline end-to-end.
- **`.json`** — Structured source-of-truth data used by the mock LLM provider for deterministic canned responses.

Each scenario showcases both strengths and honest limits of the system.

## Invoice Files

| # | Files | Product | Chapter | Country | Key Scenario |
|---|-------|---------|---------|---------|---------------|
| 1 | `electronics_us_laptop.{json,pdf}` | Laptop computers (portable) | 84/85 | United States | **Simple classification** — no preference, standard MFN duty. GSP graduated for chapter 84. |
| 2 | `beef_brazil_frozen.{json,pdf}` | Frozen boneless beef cuts | 02 | Brazil | **GSP graduated** — Brazil lost GSP preference for ch.02; specific duty exposure (€/kg). |
| 3 | `steel_china_rebar.{json,pdf}` | Steel concrete reinforcing bars | 72/73 | China | **ADD/CVD risk** — anti-dumping and countervailing duties apply to Chinese steel. |
| 4 | `wine_chile_red.{json,pdf}` | Red wine (bottled, 13.5% ABV) | 22 | Chile | **FTA preference** — EU-Chile FTA; multi-line invoice with freight/insurance. |
| 5 | `textiles_bangladesh_tshirt.{json,pdf}` | Men's cotton T-shirts (knitted) | 61 | Bangladesh | **EBA preference** — Everything But Arms scheme; textile-specific rules of origin. |
| 6 | `electronics_china_battery.{json,pdf}` | Lithium-ion battery packs | 85 | China | **Dual-use + classification ambiguity** — batteries can fall under 8507 or 8471 depending on use. |

## How to Use

### With the Chat Interface
1. Start the app: `python -m app.main`
2. Navigate to the Chat page
3. Paste the product description from any demo file into the chat
4. Or upload a demo **PDF** (preferred) or JSON file — the system will process it through OCR extraction

### With the Batch Processor
1. Start the app
2. Navigate to the Batch page
3. Upload one or more demo **PDF** invoices (or JSON files)
4. Review and confirm the OCR extraction
5. Process the batch

### Regenerating PDFs

If you edit the JSON seed data, regenerate the PDFs with:

```bash
python data/demo/generate_pdfs.py
```

Requires `reportlab>=4.0` (included in project dependencies).

### With Mock LLM (No API Key Required)
Set the environment variable:
```bash
export CUSTOMS_USE_MOCK_LLM=true
python -m app.main
```

The mock provider (`core/mock_llm_provider.py`) returns sensible canned answers for these demo products, so the demo runs without any LLM API keys.

## What Each Demonstrates

1. **Laptops (US)** — Straightforward GIR 1 classification to 8471.30.00. No preferential agreement between EU and US for this chapter. Demonstrates high-confidence classification with clear alternatives.

2. **Frozen Beef (Brazil)** — Shows GSP graduation (Brazil lost GSP for ch.02), specific duty rates (€/kg not ad valorem), and the importance of checking anti-dumping measures. Honest about preference limits.

3. **Steel Rebar (China)** — Demonstrates ADD/CVD detection and regulatory warnings. Shows the system surfacing trade defence instruments and flagging them for the declarant.

4. **Wine (Chile)** — Multi-line invoice (FOB + freight + insurance) that triggers CIF adjustment. EU-Chile FTA provides preference. Demonstrates valuation cascade and FTA origin determination.

5. **T-shirts (Bangladesh)** — Textiles under EBA (Everything But Arms). Demonstrates chapter-specific tolerance rules, double transformation requirement, and preference for LDC-origin goods.

6. **Batteries (China)** — Classification ambiguity (8507 vs. 8471 depending on intended use). Demonstrates the clarification loop and GIR 3(a) analysis.

## Data Format (JSON)

Each JSON file follows this schema:
```json
{
  "invoice_number": "...",
  "invoice_date": "DD-MM-YYYY",
  "seller": { "name": "...", "country": "..." },
  "buyer": { "name": "...", "country": "EU" },
  "currency": "EUR",
  "incoterm": "FOB",
  "items": [
    {
      "description": "...",
      "hs_code_hint": "...",
      "quantity": ...,
      "unit": "...",
      "unit_price": ...,
      "total_price": ...,
      "origin_country": "...",
      "notes": "..."
    }
  ],
  "additional_costs": {
    "freight_to_eu_border": ...,
    "insurance": ...,
    "other": ...
  }
}
```