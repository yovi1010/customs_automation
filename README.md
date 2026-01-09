# Customs Assistant

End-to-end AI-powered customs classification, origin determination, and valuation assistant.

## Features

- **TARIC Classification**: One-shot classification with clarification flow (4-8 seconds vs 60s)
- **ECJ Rulings**: Automatic search for relevant European Court of Justice decisions
- **Origin Determination**: RAG-based preferential origin assessment
- **Customs Valuation**: Document extraction and value calculation (coming soon)

## Architecture

```
src/customs_assistant/
├── core/           # LLM providers, models, session management
├── classification/ # TARIC code classification + ECJ search
├── origin/         # Origin determination (RAG)
├── valuation/      # Customs value calculation
├── data/           # HS/CN notes, origin rules
└── app/            # FastAPI + Dash UI
```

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

# Run Chat UI
python -m customs_assistant.app.chat_ui
```

## Usage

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

## Configuration

### Centralized Model Configuration

All model settings are in `src/customs_assistant/core/config.py`. Override via environment variables:

```bash
# Copy example config
cp .env.example .env

# Edit .env with your API keys and model preferences
# Classification (TARIC code)
CUSTOMS_CLASSIFICATION_PROVIDER=openai
CUSTOMS_CLASSIFICATION_MODEL=gpt-4o-mini

# ECJ Search
# Google: Native search (best results, requires billing)
# OpenAI: Manual URL fetching (fallback)
CUSTOMS_ECJ_PROVIDER=openai
CUSTOMS_ECJ_MODEL=gpt-4o

# Origin determination
CUSTOMS_ORIGIN_PROVIDER=openai
CUSTOMS_ORIGIN_MODEL=gpt-4o-mini

# Valuation
CUSTOMS_VALUATION_PROVIDER=openai
CUSTOMS_VALUATION_MODEL=gpt-4o-mini
```

### View Current Config

```bash
python config_tool.py              # Show current configuration
python config_tool.py --show-models # List all available models
```

### Recommended Models

| Task | Provider | Model | Why |
|------|----------|-------|-----|
| Classification | OpenAI | gpt-4o-mini | Fast, accurate, cost-effective |
| ECJ Search | Google | gemini-2.0-flash | Only provider with web search |
| Origin | OpenAI | gpt-4o-mini | Good balance of speed/accuracy |
| Valuation | OpenAI | gpt-4o-mini | Structured output for invoices |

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
