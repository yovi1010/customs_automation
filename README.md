# Customs Assistant

End-to-end AI-powered customs classification, origin determination, and valuation assistant.

## Features

- **TARIC Classification**: One-shot classification with clarification flow (4-8 seconds vs 60s)
- **Live TARIC Integration**: Real-time duty rate fetching via the official EU SOAP API.
- **Declarability Check**: Automatic validation to ensure TARIC codes are valid leaf nodes (headings are rejected).
- **ECJ Rulings**: Automatic search for relevant European Court of Justice decisions.
- **BTI Search**: Integration with Binding Tariff Information database for precedent lookup.
- **Audit Trail Export**: Generate exhaustive JSON/Markdown reports of classification decisions including legal context.
- **Origin Determination**: RAG-based preferential origin assessment.
- **Customs Valuation**: Automated customs value calculation based on Incoterms (CIF, FOB, EXW, etc.) and invoice extractions.

## Architecture

src/customs_assistant/
├── core/           # LLM providers, models, session management
├── classification/ # TARIC code classification + ECJ search
│   ├── bti_search.py   # BTI database search
│   └── ecj_search.py   # ECJ ruling search
├── origin/         # Origin determination (RAG)
├── valuation/      # Customs value calculation & live duty rates
│   ├── calculator.py   # UCC valuation methods
│   └── duty_service.py # Live EU TARIC SOAP API client
├── export/         # Audit trail export (JSON/Markdown)
├── data/           # HS/CN notes, origin rules
└── app/            # FastAPI + Dash UI (WIP)

## Quick Start

```bash
# Install
pip install -e .

# Set environment variables
export OPENAI_API_KEY=...
export ANTHROPIC_API_KEY=...
export GOOGLE_API_KEY=...

# Run API
python -m customs_assistant.app.api

# Setup BTI Database (One-time)
python setup_bti_database.py --csv-dir data/bti_csvs

# Run Chat UI
python -m customs_assistant.app.chat_ui
```

## Usage

### Classification & Origin

```python
from customs_assistant import CustomsAssistant

assistant = CustomsAssistant()

# Classify a product
result = await assistant.classify("frozen boneless beef cuts for retail sale")
print(result.taric_code)  # 0202305090
print(result.ecj_rulings)  # Relevant court decisions

# Determine origin
origin = await assistant.determine_origin(
    hs_code="020230",
    agreement="eu_uk_tca",
    question="Can I get preferential treatment if beef is from UK?"
)
```

### Live Duty Rate & Valuation

```python
from customs_assistant.valuation.duty_service import TaricDutyService

# Fetch live duty rate (validates if code is declarable)
service = TaricDutyService()
rate = service.get_duty_rate("8471300000", "US")  # Laptops from US
print(f"Duty Rate: {rate}%")  # 0.0%
```

## Local Testing & Verification

Several scripts are provided to test core integrations locally without the full UI:

- `tests/test_taric_api.py`: Tests live connection to EU TARIC database with multiple scenarios.
- `manual_verify_integration.py`: Simulates a full session (Classification -> Valuation -> Duty calculation).
- `debug_taric_declarable.py`: Utility to check if a TARIC code is a valid leaf node for customs.

## Configuration

### Centralized Model Configuration

All model settings are in `src/customs_assistant/core/config.py`. Override via environment variables:

```bash
# Copy example config
cp .env.example .env

# Edit .env with your API keys and model preferences
# Classification (TARIC code)
CUSTOMS_CLASSIFICATION_PROVIDER=openai
CUSTOMS_CLASSIFICATION_MODEL=gpt-5-mini

# ECJ Search
CUSTOMS_ECJ_PROVIDER=google
CUSTOMS_ECJ_MODEL=gemini-2.0-flash

# Origin determination
CUSTOMS_ORIGIN_PROVIDER=openai
CUSTOMS_ORIGIN_MODEL=gpt-5-mini

# Valuation
CUSTOMS_VALUATION_PROVIDER=openai
CUSTOMS_VALUATION_MODEL=gpt-5-mini
```

### Rate Limiting (Batch Processing)

To avoid hitting API rate limits during batch processing, configure the requests per minute:

```bash
# Free tier (default, safe for 5 RPM limits)
export CUSTOMS_BATCH_RPM=4

# Paid tier (adjust based on your quota)
export CUSTOMS_BATCH_RPM=60
```

The batch processor will automatically space requests to stay under your limit. Default is 4 RPM (~15 seconds between items) to safely work with free tier API quotas.

### View Current Config

```bash
python config_tool.py              # Show current configuration
python config_tool.py --show-models # List all available models
```

### Recommended Models

| Task | Provider | Model | Why |
|------|----------|-------|-----|
| Classification | OpenAI | gpt-5-mini | Fast, accurate, cost-effective |
| ECJ Search | Google | gemini-2.0-flash | Only provider with web search |
| Origin | OpenAI | gpt-5-mini | Good balance of speed/accuracy |
| Valuation | OpenAI | gpt-5-mini | Structured output for invoices |

### Where Models Are Used

```
src/customs_assistant/
├── core/
│   ├── config.py           ← 🎯 CENTRALIZED CONFIG (start here!)
│   └── llm_providers.py    ← Factory that reads config
├── classification/
│   ├── classifier.py       ← Uses config.classification
│   └── ecj_search.py       ← Uses config.ecj_search
├── origin/
│   └── engine.py           ← Uses config.origin
└── valuation/
    └── extractor.py        ← Uses config.valuation
```

Note: <https://ec.europa.eu/taxation_customs/dds2/ebti/daily_publications.jsp?Lang=en> --> to extract new BTI data
