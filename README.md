# Customs Automation Platform

[![CI](https://github.com/yovi1010/customs_automation/actions/workflows/ci.yml/badge.svg)](https://github.com/yovi1010/customs_automation/actions/workflows/ci.yml)

Document-driven customs preparation and review, with AI-assisted extraction, classification, origin assessment, and valuation.

The main BATCH workflow turns document packets into reviewable declaration drafts: upload → extract and reconcile evidence → resolve disputes → normalize and group goods lines → review customs decisions → export Excel and audit outputs.

Human review remains explicit and auditable. Provisional suggestions are not approved evidence, final legal advice, or autonomous customs filing.

## Features

- **Document Packet Extraction**: PDF text/OCR, logical document segmentation, structured facts, and document/page provenance.
- **Packet Validation**: Primary-invoice selection, missing-document checks, cross-document inconsistencies, extraction coverage, and reviewer actions.
- **Declaration Line Grouping**: Deterministic classification groups using tariff candidates and product identity, preserving member-line identities.
- **TARIC Classification**: Classification candidates, clarification, declarability checks, and evidence-backed reviewer decisions.
- **Live TARIC Integration**: Real-time duty rate fetching via the official EU SOAP API.
- **Declarability Check**: Automatic validation to ensure TARIC codes are valid leaf nodes (headings are rejected).
- **ECJ Rulings**: Official-source ECJ classification precedent retrieval with deterministic relevance gating.
- **BTI Search**: Hybrid BTI retrieval with active-only display and deterministic warning gates.
- **Excel and Audit Exports**: Packet-aware workbooks, CSV results, BATCH PDF/JSON audit packs, and classification JSON/Markdown reports.
- **Origin Determination**: Preferential origin assessment with separate Chat advisory and Batch filing-readiness semantics.
- **Customs Valuation**: Automated customs value calculation based on Incoterms (CIF, FOB, EXW, etc.) and invoice extractions.
- **Packet Review and Editable Drafts**: Show meaningful cross-document disputes, retain field citations, and calculate provisional suggestions without requiring every declaration field first.
- **BG415A Draft XML Export**: Incomplete work-in-progress XML and a separate feature-flagged, approved-snapshot export with readiness checks and local XSD validation.
- **Durable BATCH Processing**: SQLite-backed jobs and source files, stage leases, progress checkpoints, recovery, and retention handling.

## Architecture

```text
app/                               # FastHTML UI, routes, HTMX surfaces, file repository
├── pages/batch_flow/               # Upload, analysis, disputes, editable draft, declaration
├── pages/batch/                    # BATCH review and domain-detail surfaces
└── main.py                        # Application wiring and shared routes/exports
src/customs_assistant/
├── batch/                         # Job runner, decision pipeline, line grouping, exports
│   └── document_intelligence/      # DocumentBundle, extraction, validation, review snapshots
├── core/                          # Config, LLM abstraction, shared models, content, duty service
├── classification/                # TARIC classification, BTI/ECJ retrieval and evidence gates
├── origin/                        # Advisory and declaration-origin workflows
├── valuation/                     # Valuation methods, evidence, and declaration worksheets
├── export/                        # Classification audit reports (JSON/Markdown)
├── audit_pack/                    # BATCH audit-pack exports (PDF/JSON)
├── misv/                          # BG415A mapping, XML, snapshots, schema validation
├── observability/                 # Redacted telemetry and runtime health
└── data/                          # Packaged reference data and indexes
tests/                             # Unit, workflow, packet-regression and integration tests
docs/                              # Architecture, operations, mapping and acceptance contracts
```

## Quick Start

```bash
# Install (Python 3.11+)
pip install -e .

# Copy configuration and set keys for the providers you use
cp .env.example .env
export OPENAI_API_KEY=...
# For Mistral OCR on scanned documents/images:
export MISTRAL_API_KEY=...

# Run App (FastHTML UI)
python app/main.py

# Run App with mocked LLM responses (OCR/TARIC remain separate)
CUSTOMS_USE_MOCK_LLM=true python app/main.py

# Setup BTI Database (One-time)
python setup_bti_database.py --csv-dir data/bti_csvs

# Optional: build BTI vector sidecar for hybrid product retrieval
python setup_bti_database.py --csv-dir data/bti_csvs --build-vector-index

# Setup ECJ Local Search Index (One-time, see below)
python setup_ecj_index.py
```

For PowerShell, set variables before starting the app:

```powershell
$env:CUSTOMS_USE_MOCK_LLM = 'true'
python app/main.py
```

Mock mode needs no LLM key for mocked calls, but does not disable external OCR, TARIC, or embedding requests. Use the offline packet fixtures below for verification without live services.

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

1. Upload the packet, review document types, and select its main invoice. Extraction retains document/page evidence and treats supporting documents separately from primary goods rows.
2. Review meaningful cross-document disputes and extraction issues. Corrections and source choices are recorded in review state.
3. Open the editable Draft and inspect provisional classification, origin, valuation, and duty suggestions. Missing declaration fields remain editable.
4. Explicitly confirm review. Approved downstream processing is bound to the reviewed packet snapshot and source line set; provisional calculations do not themselves approve evidence.
5. Review domain decisions and declaration readiness, then export the current draft or reviewed outputs through the appropriate export path.

When no meaningful cross-document disputes remain, the flow opens Draft and starts provisional suggestions automatically. Missing fields stay editable even after a calculation failure. Source actions open the cited document/page when provenance is available.

Confirming review is a separate audited action; opening Draft or calculating suggestions does not approve the evidence. The full declaration form and unsigned work-in-progress XML use the same current reviewed/preview data. Missing or unavailable TARIC, origin, and duty results remain explicitly unresolved. After a source or declaration-date change, recalculate affected results before reviewing them again.

See the [September 2026 packet workflow release summary](docs/plans/packet_workflow_release_2026-09-24.md) for configuration boundaries, implementation references, and verification limits.

The authoritative bundle path runs through `BatchProcessor` and `BatchDecisionPipeline`: normalization, deterministic classification grouping, classification workbenches, valuation worksheets, origin assessment, and TARIC/NTM enrichment. Expected domain failures can preserve completed outputs while exposing the failed domain for review. Approval and line-integrity failures block approved processing.

### BATCH Excel, CSV, and audit packs

Exports are scoped to the current user's job:

| Output | Route | Contents |
| --- | --- | --- |
| Excel | `/batch/export/<job_id>/excel` | Packet-aware declaration workbook when review data exists; otherwise Items and Decision Audit sheets |
| CSV | `/batch/export/<job_id>/csv` | Line-item results |
| PDF audit pack | `/batch/export/<job_id>/audit-pack` | Reviewable BATCH decision and evidence report |
| JSON audit pack | `/batch/export/<job_id>/audit-pack.json` | Structured audit-pack data |

Packet workbooks include Declaration Lines, EUCDM Field Map, Evidence Dossier, Packet Summary, Line Groups, Validation Issues, Classification Review, TARIC NTM Status, Review Issues, and Correction Events. Packet Comparison and Packet Checks sheets are included when their data is available. Missing enrichment remains explicitly unresolved; downloading a workbook does not approve the declaration.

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
    question="Under the EU-UK TCA, can beef from the UK receive preferential treatment?"
)
```

Run these async calls inside an async function or an environment supporting top-level `await`. Codes and conclusions depend on the supplied evidence; the example code is illustrative.

### Origin: Chat Advisory vs Batch Filing

Origin has two operating modes:

- **Chat advisory** is a consultant workflow. It may say a product likely qualifies when the user confirms the accepted proof basis and transport facts, but the answer remains conditional on the documents being valid and retained.
- **Batch declaration preparation** keeps origin readiness strict: unresolved product-specific rules (PSR) and proof requirements remain review blockers. Reviewer proof acknowledgements and overrides are explicit and auditable. The app does not submit declarations.

See [Origin Advisory vs Filing Readiness](docs/origin_advisory_vs_filing.md) for the full flow diagrams, behavior matrix, and testing contract.

### Batch BG415A Draft XML Export

There are two distinct unsigned MISV 5.07 BG415A export paths:

| Path | Requirements and meaning |
| --- | --- |
| `/batch/flow/<job_id>/export/xml` | Work-in-progress XML from current draft/preview data. Can be incomplete; requires draft lines and rejects export during recalculation. Does not require snapshot approval or `CUSTOMS_FEATURE_XML_EXPORT`. |
| `/batch/export/<job_id>/xml` | Guarded export from an immutable, approved declaration snapshot. Requires the feature flag, readiness/schema checks, exact-hash approval, and durable acknowledgement. |

The work-in-progress response identifies itself with `X-BG415A-Draft-Only: true` and `X-BG415A-Incomplete: true`; it does not carry the guarded path's readiness guarantee.

To enable the guarded snapshot path before starting the app:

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

# Inside an async function or an environment supporting top-level await
service = TaricDutyService()
rate = await service.get_duty_rate("8471300000", "US")
if rate is None:
    print("Duty rate unresolved: review evidence and service availability")
elif rate == -1.0:
    print("Duty expression requires manual calculation")
else:
    print(f"Duty Rate: {rate}%")
```

## Local Testing & Verification

Install test tooling with `pip install -e ".[dev]"`. Start with the offline packet-regression command above or a targeted unit/workflow test:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/test_batch_flow_draft_xml_export.py tests/test_batch_export.py tests/test_batch_job_recovery.py tests/test_batch_approval_decision_gate.py tests/test_batch_partial_domain_results.py -q
```

Unit/workflow tests should isolate OCR, LLM, TARIC, and other network dependencies. Mock LLM mode alone is not a network-isolation guarantee. Live integration tests require explicit opt-in and provider configuration; do not use them as offline smoke tests.

Additional integration/debugging utilities are available; inspect their live-service requirements before running:

- `tests/test_taric_api.py`: Tests live connection to EU TARIC database with multiple scenarios.
- `manual_verify_integration.py`: Simulates a full session (Classification -> Valuation -> Duty calculation).
- `debug_taric_declarable.py`: Utility to check if a TARIC code is a valid leaf node for customs.

## BATCH Storage and Runtime Readiness

The application uses authoritative SQLite-backed job and raw-file repositories. Durable stage claims/leases, progress checkpoints, and startup recovery support eligible interrupted work; unresolved review state remains visible instead of being treated as success.

| Setting | Default | Purpose |
| --- | --- | --- |
| `CUSTOMS_BATCH_JOB_REPOSITORY_PATH` | `~/.customs_automation/batch_jobs.sqlite` | Jobs, stage state, and derived artifacts |
| `CUSTOMS_BATCH_FILE_REPOSITORY_PATH` | `data/batch_files.db` | Owner-scoped raw documents |
| `CUSTOMS_BATCH_RETENTION_TTL_MINUTES` | `120` | Shared inactivity TTL for raw sources and derived jobs |

Use writable storage and plan retention deliberately for longer review sessions. Recovery applies to eligible durable work, not a guarantee that every failed provider operation resumes automatically.

Runtime diagnostics distinguish developer, production-ready, and degraded-review modes. Readiness checks cover the product master, origin index, OCR, LLM configuration, TARIC content, and active schema release. Missing capabilities restrict readiness even when the UI starts. Protected environments also require a non-development `SESSION_SECRET`.

Inspect `/health/readiness` and the BATCH readiness banner. Startup checks are read-only and offline; they validate configuration and assets, not live-provider reachability or legal correctness. The bundled locally unverified MISV schema does not establish production readiness.

See [Production Readiness](docs/production_readiness.md), [BATCH Security](docs/batch_security.md), and [OCR/LLM Privacy](docs/security/ocr_llm_privacy.md).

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

# ECJ Search Mode: "local" (default) or "llm" (provider-backed discovery)
CUSTOMS_ECJ_MODE=local

# Optional per-domain override examples:
CUSTOMS_ECJ_PROVIDER=google
# Set CUSTOMS_ECJ_MODEL to a model supported by your configured provider.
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

### Mock LLM Development & Testing

Set `CUSTOMS_USE_MOCK_LLM=true` to select predefined responses through the LLM provider abstraction. Mocked LLM calls require no provider key and incur no LLM API charges.

```bash
# Start web app with mock LLM
CUSTOMS_USE_MOCK_LLM=true python app/main.py

# Run the offline packet regression suite
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/regression/test_packet_regression.py -m packet_regression -q
```

The mock provider supports development of classification, origin, valuation, text extraction, and clarification flows. It does not reproduce live model quality or perform real OCR. Mistral OCR, live TARIC, and embedding clients have separate network paths; the mock flag does not disable them. See [Cost Saving Guide](COST_SAVING_GUIDE.md) for additional options including Ollama.

### Rate Limiting (Batch Processing)

To avoid hitting API rate limits during batch processing, configure the requests per minute:

```bash
# Code default
export CUSTOMS_BATCH_RPM=30

# Example for a lower provider quota
export CUSTOMS_BATCH_RPM=4

# Paid tier (adjust based on your quota)
export CUSTOMS_BATCH_RPM=60
```

The shared BATCH limiter spaces calls that acquire it. The code default is 30 RPM (approximately two seconds between acquisitions); 4 RPM gives approximately 15 seconds. These are call intervals, not per-item completion times: each line may require multiple operations, and separate OCR/embedding clients are not governed by a universal quota. Configure the limit for your provider and deployment.

### View Current Config

```bash
python config_tool.py              # Show current configuration
python config_tool.py --show-models # List all available models
```

### BATCH Configuration Defaults

These are code defaults, not a statement about the configuration of a running deployment. Environment overrides and extraction-profile selection can change them.

| Setting | Code default | Scope |
| --- | --- | --- |
| `CUSTOMS_EXTRACTION_PROFILE` | `legacy` | Versioned document extraction profile |
| `CUSTOMS_DOCUMENT_EXTRACTION_PROVIDER` / `CUSTOMS_DOCUMENT_EXTRACTION_MODEL` | `openai` / `gpt-5-mini` | Extraction when the profile does not pin a model |
| `CUSTOMS_BATCH_CLASSIFICATION_PROVIDER` / `CUSTOMS_BATCH_CLASSIFICATION_MODEL` | `openai` / `gpt-6-luna` | BATCH classification, with global settings as fallbacks |
| `CUSTOMS_OCR_PRIMARY_PROVIDER` | `mistral` | OCR provider; uses `MISTRAL_API_KEY` |
| `CUSTOMS_APPROVED_EXTRACTION_HANDOFF_ENABLED` | `true` | Approved snapshot handoff into declaration domains |
| `CUSTOMS_ECJ_MODE` | `local` | ECJ candidate retrieval mode |
| `CUSTOMS_FEATURE_XML_EXPORT` | `false` | Guarded snapshot XML export; does not disable work-in-progress XML |

The `mistral_luna_v1` extraction profile pins interpretation to OpenAI `gpt-6-luna`; its name does not itself select or configure OCR.

### Where Models Are Used

```text
src/customs_assistant/
├── core/
│   ├── config.py                  # Model, profile, storage and runtime settings
│   ├── extraction_profiles.py     # Immutable extraction deployment profiles
│   └── llm_providers.py           # Shared provider factory and mock selection
├── batch/
│   ├── document_intelligence/     # Extraction, verification and repair
│   └── decision_pipeline.py      # BATCH classification and domain orchestration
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

## ECJ Local Search

The default ECJ mode is `local`. It retrieves candidates from a locally built index; `CUSTOMS_ECJ_MODE=llm` selects provider-backed discovery instead.

The local index uses EUR-Lex SPARQL retrieval during construction and OpenAI embeddings for semantic search. Local index storage does not imply fully offline operation: building the index and generating query embeddings can use external services and incur provider charges.

### How It Works

1. **One-time build**: Retrieves cases matching the index builder's SPARQL query, extracts text, and generates embeddings
2. **Periodic updates**: Re-run to refresh the index with additional cases
3. **At query time**: Use embeddings to retrieve a broad candidate set, then
   apply deterministic gates before any case is shown

Costs and latency depend on the provider, model, input size, index coverage, and retrieval mode. No fixed price or completion-time guarantee is implied.

### Setup ECJ Local Search

```bash
# Ensure OPENAI_API_KEY is set
export OPENAI_API_KEY=your-key-here

# Test with a small case set first
python setup_ecj_index.py --test

# Build the index (uses network services and embeddings)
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

Choose an update cadence appropriate to your evidence freshness requirements. For example, a monthly refresh on a Unix server:

```bash
# Add to crontab for monthly updates
0 0 1 * * cd /path/to/app && python setup_ecj_index.py --update
```
