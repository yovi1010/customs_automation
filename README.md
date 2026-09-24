# Customs Assistant

[![CI](https://github.com/yovi1010/customs_automation/actions/workflows/ci.yml/badge.svg)](https://github.com/yovi1010/customs_automation/actions/workflows/ci.yml)

End-to-end AI-powered customs classification, origin determination, and valuation assistant.

## Features

- **TARIC Classification**: One-shot classification with clarification flow (4-8 seconds vs 60s)
- **Live TARIC Integration**: Real-time duty rate fetching via the official EU SOAP API.
- **Declarability Check**: Automatic validation to ensure TARIC codes are valid leaf nodes (headings are rejected).
- **ECJ Rulings**: Official-source ECJ classification precedent retrieval with deterministic relevance gating.
- **BTI Search**: Hybrid BTI retrieval with active-only display and deterministic warning gates.
- **Audit Trail Export**: Generate exhaustive JSON/Markdown reports of classification decisions including legal context.
- **Origin Determination**: Preferential origin assessment with separate Chat advisory and Batch filing-readiness semantics.
- **Customs Valuation**: Automated customs value calculation based on Incoterms (CIF, FOB, EXW, etc.) and invoice extractions.
- **Packet Review and Editable Drafts**: Show meaningful cross-document disputes, retain field citations, and calculate provisional suggestions without requiring every declaration field first.
- **BG415A Draft XML Export**: Generate guarded, unsigned MISV 5.07 BG415A XML drafts from reviewed batch declarations with readiness JSON and local XSD validation.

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
├── misv/           # MISV BG415A draft XML export models, mapper, writer, schema validation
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

# Optional: build BTI vector sidecar for hybrid product retrieval
python setup_bti_database.py --csv-dir data/bti_csvs --build-vector-index

# Setup ECJ Local Search Index (One-time, see below)
python setup_ecj_index.py
```

## Packet Regression And Codex Guardrails

Offline packet snapshots for SET_5 through SET_9 can be run without live OCR,
LLM, TARIC, or raw PDFs:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/regression/test_packet_regression.py -m packet_regression -q
```

For the release-safety matrix, live verification gate, and Codex task rules,
see [Packet Acceptance Test Matrix](docs/packet_acceptance_matrix.md) and
[Codex Tasking Guardrails](docs/codex_tasking.md).

## Usage

### Document packets

Upload the packet, select its main invoice, and review document classification. The next screen presents meaningful cross-document disputes; when none remain, the flow opens Draft and starts provisional suggestions automatically. Missing fields stay editable in Draft, including after a calculation failure. Source actions open the cited document/page when provenance is available.

Confirming review is a separate audited action; opening Draft or calculating suggestions does not approve the evidence. The full declaration form and unsigned work-in-progress XML use the same current reviewed/preview data. Missing or unavailable TARIC, origin, and duty results remain explicitly unresolved. After a source or declaration-date change, recalculate affected results before reviewing them again.

See the [September 2026 packet workflow release summary](docs/plans/packet_workflow_release_2026-09-24.md) for configuration boundaries, implementation references, and verification limits.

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

### Origin: Chat Advisory vs Batch Filing

Origin has two operating modes:

- **Chat advisory** is a consultant workflow. It may say a product likely qualifies when the user confirms the accepted proof basis and transport facts, but the answer remains conditional on the documents being valid and retained.
- **Batch filing** is declaration-preparation logic. It stays strict and blocks direct filing unless the PSR and origin evidence pack are filing-ready.

See [Origin Advisory vs Filing Readiness](docs/origin_advisory_vs_filing.md) for the full flow diagrams, behavior matrix, and testing contract.

### Batch BG415A Draft XML Export

Reviewed batch declaration data can be mapped to a local, unsigned MISV 5.07
BG415A XML draft for operator review. Enable the feature flag before starting
the app:

```bash
CUSTOMS_FEATURE_XML_EXPORT=true python app/main.py
```

The XML setup surface is available at `/batch/export/<job_id>/xml/setup` and
readiness JSON at `/batch/export/<job_id>/xml/readiness`. XML download is bound
to an immutable declaration snapshot: create the snapshot, approve its exact
hash, record a durable acknowledgement, then call
`/batch/export/<job_id>/xml?snapshot_id=<id>&acknowledgement_id=<id>`.

This is not live MISV filing. The generated XML is unsigned, not submitted, and
does not represent customs acceptance, clearance, or legal advice. See
[MISV BG415A Draft Export](docs/misv_bg415a_draft_export.md),
[MISV BG415A Field Mapping](docs/misv_bg415a_field_mapping.md), and
[MISV BG415A Limitations And Guardrails](docs/misv_bg415a_limitations.md).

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

# Edit .env with your API keys and default model preference.
# This default is used by classification, ECJ LLM search, origin, and valuation.
CUSTOMS_LLM_PROVIDER=openai
CUSTOMS_LLM_MODEL=gpt-5-mini

# ECJ Search Mode: "local" (recommended, cheap) or "llm" (expensive, real-time)
CUSTOMS_ECJ_MODE=local

# Optional per-domain override examples:
CUSTOMS_ECJ_PROVIDER=google
CUSTOMS_ECJ_MODEL=gemini-2.0-flash
```

Batch extraction also has a separate versioned profile. `CUSTOMS_EXTRACTION_PROFILE=mistral_luna_v1` pins its interpretation calls to OpenAI `gpt-6-luna`; the other registered profiles are `legacy` and `candidate_r3`. A profile without a model override uses `CUSTOMS_DOCUMENT_EXTRACTION_PROVIDER` and `CUSTOMS_DOCUMENT_EXTRACTION_MODEL`. Batch classification uses `CUSTOMS_BATCH_CLASSIFICATION_PROVIDER` and `CUSTOMS_BATCH_CLASSIFICATION_MODEL`, with global settings as fallbacks; set these explicitly if batch classification must stay on Luna independently of the global model. A global model change alone does not select the extraction profile or OCR provider. Restart workers after changing configuration. Production profile promotion remains subject to the [activation and rollback gates](docs/quality/extraction_profile_operations.md).

### DeepSeek (Low-Cost Text Models)

DeepSeek is supported through its OpenAI-compatible API for text-based tasks.
Use `deepseek-v4-flash` for classification, origin, valuation, and batch text
extraction. Vision/image inputs are not supported by the current DeepSeek
adapter.

```bash
DEEPSEEK_API_KEY=your_deepseek_api_key_here

CUSTOMS_LLM_PROVIDER=deepseek
CUSTOMS_LLM_MODEL=deepseek-v4-flash

# Optional: if you need a non-default endpoint
# DEEPSEEK_BASE_URL=https://api.deepseek.com
```

### NVIDIA NIM / Integrate Models

NVIDIA is supported through the central LLM provider abstraction. Set the global
provider to `nvidia`, then switch `CUSTOMS_NVIDIA_MODEL_PROFILE` to test another
hosted model across the app without code changes.

```bash
NVIDIA_API_KEY=your_nvidia_api_key_here

CUSTOMS_LLM_PROVIDER=nvidia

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

## Precedent Retrieval

High-level retrieval behavior is documented in [docs/precedent_retrieval.md](docs/precedent_retrieval.md).

In short:

- **ECJ** retrieval may use embeddings or LLM/web discovery to find candidates,
  but only official EUR-Lex-backed customs-classification cases that pass the
  deterministic relevance gate are displayed.
- **BTI** retrieval is split between pre-classification evidence and final-code
  display. Pre-classification BTIs can lower confidence when strong comparable
  active BTIs point to incompatible codes. Final displayed BTIs must remain
  active and code-compatible with the selected TARIC/CN code.
- Numeric retrieval scores remain internal and are not shown to end users.

Note: <https://ec.europa.eu/taxation_customs/dds2/ebti/daily_publications.jsp?Lang=en> remains the official BTI daily publication source used for local BTI refresh.

---

## ECJ Local Search (Cost-Effective Alternative)

The default ECJ search uses LLM-powered web search, which can be expensive ($0.01-0.10 per query).
The **ECJ Local Search** module provides a free alternative using:

1. **EUR-Lex SPARQL API** - Free access to EU legal data
2. **OpenAI Embeddings** - Low-cost semantic search (~$0.00002 per query)

### How It Works

1. **One-time build**: Downloads all ECJ customs tariff cases (~1,700 cases) via SPARQL, extracts text, and generates embeddings
2. **Periodic updates**: Re-run to add new cases (ECJ publishes ~10-30 customs cases/year)
3. **At query time**: Use embeddings to retrieve a broad candidate set, then
   apply deterministic gates before any case is shown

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

The local search layer is candidate retrieval only. Runtime display in the app
still requires official-source verification, same/competing heading evidence,
classification-issue detection, product overlap, and a deterministic relevance
score of at least `0.8`.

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
