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

Set your preferred LLM provider in environment:

```bash
# Options: openai, anthropic, google
export CUSTOMS_LLM_PROVIDER=openai
export CUSTOMS_LLM_MODEL=gpt-5-mini
```
