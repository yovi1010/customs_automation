# Customs Assistant

[![CI](https://github.com/yovi1010/customs_automation/actions/workflows/ci.yml/badge.svg)](https://github.com/yovi1010/customs_automation/actions/workflows/ci.yml)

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
├── core/           # LLM providers, models, session management, duty service
│   └── duty_service.py # Live EU TARIC SOAP API client (shared)
├── classification/ # TARIC code classification + ECJ search
│   ├── bti_search.py       # BTI database search
│   ├── ecj_search.py       # ECJ ruling search (LLM-based, expensive)
│   └── ecj_local_search.py # ECJ ruling search (local embeddings, cheap) ⭐
├── origin/         # Origin determination (RAG)
├── valuation/      # Customs value calculation
├── export/         # Audit trail export (JSON/Markdown)
├── data/           # HS/CN notes, origin rules, ECJ index
│   └── ecj_index/  # Local ECJ embeddings index
└── app/            # FastAPI + Dash UI (WIP)

## Quick Start

```bash
# Install
pip install -e .

# Set environment variables
export OPENAI_API_KEY=...
export ANTHROPIC_API_KEY=...
export GOOGLE_API_KEY=...

# Run App (FastHTML UI)
python app/main.py

# Run App with mock LLM (no API keys needed, zero cost)
CUSTOMS_USE_MOCK_LLM=true python app/main.py

# Setup BTI Database (One-time)
python setup_bti_database.py --csv-dir data/bti_csvs

# Setup ECJ Local Search Index (One-time, see below)
python setup_ecj_index.py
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
origin = await assistant.query_origin(
    hs_code="020230",
    agreement="eu_uk_tca",
    question="Can I get preferential treatment if beef is from UK?"
)
```

### Live Duty Rate & Valuation

```python
from customs_assistant.core.duty_service import TaricDutyService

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

# ECJ Search Mode: "local" (recommended, cheap) or "llm" (expensive, real-time)
CUSTOMS_ECJ_MODE=local

# Only used when ECJ_MODE=llm:
CUSTOMS_ECJ_PROVIDER=google
CUSTOMS_ECJ_MODEL=gemini-2.0-flash

# Origin determination
CUSTOMS_ORIGIN_PROVIDER=openai
CUSTOMS_ORIGIN_MODEL=gpt-5-mini

# Valuation
CUSTOMS_VALUATION_PROVIDER=openai
CUSTOMS_VALUATION_MODEL=gpt-5-mini
```

### DeepSeek (Low-Cost Text Models)

DeepSeek is supported through its OpenAI-compatible API for text-based tasks.
Use `deepseek-v4-flash` for classification, origin, valuation, and batch text
extraction. Vision/image inputs are not supported by the current DeepSeek
adapter.

```bash
DEEPSEEK_API_KEY=your_deepseek_api_key_here

CUSTOMS_CLASSIFICATION_PROVIDER=deepseek
CUSTOMS_CLASSIFICATION_MODEL=deepseek-v4-flash

CUSTOMS_ORIGIN_PROVIDER=deepseek
CUSTOMS_ORIGIN_MODEL=deepseek-v4-flash

CUSTOMS_VALUATION_PROVIDER=deepseek
CUSTOMS_VALUATION_MODEL=deepseek-v4-flash

# Optional: if you need a non-default endpoint
# DEEPSEEK_BASE_URL=https://api.deepseek.com
```

### NVIDIA NIM / Integrate Models

NVIDIA is supported through the central LLM provider abstraction. Set any task
provider to `nvidia`, then switch `CUSTOMS_NVIDIA_MODEL_PROFILE` to test another
hosted model without code changes.

```bash
NVIDIA_API_KEY=your_nvidia_api_key_here

CUSTOMS_CLASSIFICATION_PROVIDER=nvidia
CUSTOMS_ORIGIN_PROVIDER=nvidia
CUSTOMS_VALUATION_PROVIDER=nvidia

# Aliases: gemma-4-31b, mistral-large-3, qwen3-coder, glm-5.1
CUSTOMS_NVIDIA_MODEL_PROFILE=qwen3-coder

# Optional overrides; leave unset to use the selected profile defaults.
# CUSTOMS_NVIDIA_TEMPERATURE=0.7
# CUSTOMS_NVIDIA_MAX_TOKENS=4096
# CUSTOMS_NVIDIA_TOP_P=0.8
# CUSTOMS_NVIDIA_STREAM=false
```

### Mock LLM (Zero-Cost Development & Testing)

Set `CUSTOMS_USE_MOCK_LLM=true` to replace all LLM calls with instant pre-defined responses — no API keys required.

```bash
# Start web app with mock LLM
CUSTOMS_USE_MOCK_LLM=true python app/main.py
.\.venv\Scripts\python.exe app\main.py

# Run tests without API costs
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/
```

The mock provider returns realistic responses for common products (laptops → `8471300000`, frozen beef → `0202305090`) and covers all workflows: classification, origin, valuation, OCR extraction, and conversational clarification. See `COST_SAVING_GUIDE.md` for the full options including Ollama (local LLMs).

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
| --- | --- | --- | --- |
| Classification | OpenAI | gpt-5-mini | Fast, accurate, cost-effective |
| ECJ Search | Google | gemini-2.0-flash | Only provider with web search |
| Origin | OpenAI | gpt-5-mini | Good balance of speed/accuracy |
| Valuation | OpenAI | gpt-5-mini | Structured output for invoices |

### Where Models Are Used

```text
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

---

## ECJ Local Search (Cost-Effective Alternative)

The default ECJ search uses LLM-powered web search, which can be expensive ($0.01-0.10 per query).
The **ECJ Local Search** module provides a free alternative using:

1. **EUR-Lex SPARQL API** - Free access to EU legal data
2. **OpenAI Embeddings** - Low-cost semantic search (~$0.00002 per query)

### How It Works

1. **One-time build**: Downloads all ECJ customs tariff cases (~1,700 cases) via SPARQL, extracts text, and generates embeddings
2. **Periodic updates**: Re-run to add new cases (ECJ publishes ~10-30 customs cases/year)
3. **At query time**: Embed the product description, find similar cases via cosine similarity

### Cost Comparison

| Method | Per-Query Cost | Notes |
| --- | --- | --- | --- |
| LLM Web Search (GPT) | $0.01-0.10 | Uses `web_search` tool |
| LLM Web Search (Gemini) | $0.005-0.02 | Google Search Grounding |
| **Local Search** | **~$0.00002** | Just one embedding call |

### Setup ECJ Local Search

```bash
# Ensure OPENAI_API_KEY is set
export OPENAI_API_KEY=your-key-here

# Test with 10 cases first (quick, ~30 seconds)
python setup_ecj_index.py --test

# Full build (~1,700 cases, takes 10-30 minutes, costs ~$0.04)
python setup_ecj_index.py

# Check index status
python setup_ecj_index.py --status

# Incremental update (add only new cases)
python setup_ecj_index.py --update
```

### Using ECJ Local Search in Code

```python
from customs_assistant.classification.ecj_local_search import ECJLocalSearch

# Initialize (loads index from disk)
searcher = ECJLocalSearch()

# Search for relevant cases
results = await searcher.search(
    query="frozen beef cuts for retail sale",
    top_k=5,
    min_similarity=0.3
)

for r in results:
    print(f"[{r['similarity']:.2f}] {r['celex']}: {r['title']}")
    print(f"  URL: {r['url']}")
```

### CLI Search

```bash
# Search from command line
python -m customs_assistant.classification.ecj_local_search --search "electronic components"
```

### Deploying to a New Server

When you deploy to a new server, you have two options:

1. **Rebuild the index** (recommended for fresh data):

   ```bash
   python setup_ecj_index.py
   ```

2. **Copy the index** (faster, same data):

   ```bash
   # Copy these files from your local machine:
   scp -r src/customs_assistant/data/ecj_index/ server:/path/to/app/src/customs_assistant/data/
   ```

The index consists of:

- `ecj_cases.json` - Case metadata (~2-5 MB)
- `ecj_embeddings.npy` - Vector embeddings (~10-20 MB)
- `ecj_metadata.json` - Index metadata

### Periodic Updates

ECJ publishes relatively few customs tariff cases (10-30/year), so monthly or quarterly updates are sufficient:

```bash
# Add to crontab for monthly updates
0 0 1 * * cd /path/to/app && python setup_ecj_index.py --update
```
