# Gemini CLI Project Context: Customs Assistant

This repository is an AI-powered customs automation platform. It handles TARIC classification, origin determination, and customs valuation using a multi-provider LLM approach and RAG.

## 🏗️ Architectural Core

- **Modular Domain Design**: Logic is strictly separated into `classification/`, `origin/`, and `valuation/`. Never import domain logic across module boundaries — shared utilities belong in `core/`.
- **Centralized Configuration**: All LLM settings, providers, and system parameters are managed in `src/customs_assistant/core/config.py`. Use `get_config()` to access settings. Never read env vars directly in domain logic.
- **Provider Abstraction**: LLM calls are abstracted through `src/customs_assistant/core/llm_providers.py`. Never call raw API clients (like `openai.ChatCompletion`, `anthropic.Anthropic`, or `google.generativeai`) directly in domain logic. Always use `get_llm_provider()`.
- **Type Safety**: Pydantic models (in `src/customs_assistant/core/models.py`) are used for all data exchange between modules. Never pass raw dicts across module boundaries.
- **Session State Machine**: The conversation flow is driven by `SessionStage` and sub-stages in `core/conversation.py`. All stage transitions must go through `ConversationHandler`.

## 🛠️ Coding Standards

- **Strict Typing**: Use Python 3.11+ type hints for all function signatures and variable declarations. Avoid `Any` — use `Union`, `Optional`, or specific types.
- **Docstrings**: All classes and public methods must have Google-style docstrings with Args, Returns, and Raises sections.
- **Async-First**: All I/O operations (LLM calls, HTTP requests, database queries) must be `async`. No synchronous I/O in domain logic.
- **Logging**:
  - `logger.debug()` for raw LLM request/response payloads.
  - `logger.info()` for flow transitions and key business events.
  - `logger.warning()` for recoverable issues (e.g., parse fallback triggered).
  - `logger.error()` for failures requiring attention.
- **Error Handling**: All LLM response parsing must have fallback logic. Follow the `_parse_response` pattern (see `classification/classifier.py`) — attempt JSON parse, fall back to regex extraction, log warnings on fallback.

## 🤖 LLM Prompt Standards

- Request JSON output from LLMs and use `json_mode=True` where supported.
- Define system prompts as uppercase module-level constants (e.g., `CLASSIFICATION_SYSTEM_PROMPT`).
- All prompts must work across OpenAI, Anthropic, and Google providers — avoid provider-specific features.
- Keep prompt templates in the module that uses them, not in shared config.

## 🔒 Security & Data Handling

- **API Keys**: Always loaded via `.env` and `python-dotenv`. Never hardcode keys or log them.
- **Input Sanitization**: User-provided product descriptions and invoice data must be treated as untrusted. Validate via Pydantic before passing to LLM prompts.
- **No PII in Logs**: Never log invoice amounts, company names, or other commercially sensitive data at INFO level or above.

## 📦 Dependencies

- All dependencies must be declared in `pyproject.toml` with minimum version pins (e.g., `>=1.0`).
- Adding a new dependency requires justification — prefer stdlib or existing deps where possible.
- Pin exact versions only for known compatibility issues.

## 🧪 Testing

- Every new feature must have a corresponding test in `tests/`.
- **Unit tests** must mock all LLM calls and external APIs. Use `unittest.mock.AsyncMock` for async providers.
- **Integration tests** (marked with `@pytest.mark.integration`) may call live APIs but must be skippable via env vars.
- **Reproduction-first bug fixing**: Before fixing a bug, create a reproduction script in `tests/reproductions/` named `repro_<issue>.py`. The script must demonstrate the failure before the fix and pass after.

## 🔄 Common Workflows

### Adding a New LLM Feature

1. Define Pydantic input/output models in the appropriate domain `models.py` (or `core/models.py` if shared).
2. Create the async function using `get_llm_provider()`.
3. Add a system prompt as an uppercase constant in the same module.
4. Implement `_parse_response` with JSON + regex fallback.
5. Write unit tests with mocked LLM responses.
6. Register in `ConversationHandler` if it's part of the session flow.

### Adding a New External API Integration

1. Add the client in `core/` or the relevant domain module.
2. Make all calls `async` via `httpx.AsyncClient`.
3. Add configuration (URLs, timeouts) to `core/config.py`.
4. Handle failures gracefully — external APIs must never crash the session.
5. Write integration tests with `@pytest.mark.integration`.

### Classification Module

- One-shot classification via `TARICClassifier` with clarification loop for ambiguous items.
- Declarability check ensures codes are valid leaf nodes (10-digit), not headings.
- BTI and ECJ lookups run in parallel for legal context enrichment.

### Origin Module

- RAG-based preferential origin assessment via `OriginEngine`.
- Conversational sub-stages collect: target market → source country → trade agreement → manufacturing details → BOM.
- Rules of origin are matched against the classified TARIC code.

### Valuation Module

- Follows the UCC Article 70–74 method cascade: Transaction Value → Identical Goods → Similar Goods.
- `ValuationOrchestrator` coordinates: invoice analysis → currency conversion (ECB) → duty rate fetch (TARIC SOAP) → duty calculation.
- Incoterms detection (CIF, FOB, EXW, etc.) drives the adjustment logic.

### Batch Processing

- Bulk classification from uploaded documents (PDF, Excel).
- OCR via Mistral for scanned documents.
- Rate limiting and chunking to respect LLM API quotas.
- Results exported as Excel with per-item classification details.

### FastHTML UI Conventions

- **Routing**: Use `@rt` decorator for defining endpoints. Follow a REST-like structure for batch and chat actions.
- **State Management**: Prefer server-side state (FastLite/SQLite) or standard FastHTML/Starlette sessions. Avoid `dcc.Store`.
- **Interactivity**: Use HTMX for partial DOM updates. Key attributes: `hx-post`, `hx-target`, `hx-swap`, and `hx-trigger`.
- **Polling**: Implement background status checks via HTMX polling (`hx-trigger="every 1s"`).
- **Styling**: Standard Bootstrap 5 classes, supplemented by `assets/styles.css`. Use FastHTML Python tags (e.g., `Div`, `Section`, `H1`) directly.
