# Customs Assistant - Project Context

You are an expert AI software engineer working on a Customs Automation Platform (Python 3.11+, FastHTML, multi-provider LLMs).

## Global Directives (Always Follow)

- **Modular Boundaries:** Logic is strictly separated into `classification/`, `origin/`, and `valuation/`. NEVER import domain logic across module boundaries. Shared utilities go in `core/`.
- **LLM Abstraction:** NEVER call raw API clients directly. Always use `get_llm_provider()` from `src/customs_assistant/core/llm_providers.py`.
- **Async-First:** All I/O (LLMs, HTTP, DB) MUST be `async`.
- **Typing:** Strict Python 3.11+ type hints are mandatory. Use Pydantic models for cross-module data exchange. No raw dicts.
- **Centralized Configuration:** All LLM settings, providers, and system parameters are managed in `src/customs_assistant/core/config.py`. Use `get_config()` to access settings. Never read env vars directly in domain logic.
- **Session State Machine:** The conversation flow is driven by `SessionStage` and sub-stages in `core/conversation.py`. All stage transitions must go through `ConversationHandler`.

## Coding Standards

- **Strict Typing:** Use Python 3.11+ type hints for all function signatures and variable declarations. Avoid `Any` — use `Union`, `Optional`, or specific types.
- **Docstrings:** All classes and public methods must have Google-style docstrings with Args, Returns, and Raises sections.
- **Async-First:** All I/O operations (LLM calls, HTTP requests, database queries) must be `async`. No synchronous I/O in domain logic.
- **Logging:**
  - `logger.debug()` for raw LLM request/response payloads.
  - `logger.info()` for flow transitions and key business events.
  - `logger.warning()` for recoverable issues (e.g., parse fallback triggered).
  - `logger.error()` for failures requiring attention.
- **Error Handling:** All LLM response parsing must have fallback logic. Follow the `_parse_response` pattern — attempt JSON parse, fall back to regex extraction, log warnings on fallback.
- **LLM Prompt Standards:** Request JSON output with `json_mode=True` where supported. Define system prompts as uppercase module-level constants. All prompts must work across OpenAI, Anthropic, and Google providers.

## Security & Data Handling

- **API Keys:** Always loaded via `.env` and `python-dotenv`. Never hardcode keys or log them.
- **Input Sanitization:** User-provided product descriptions and invoice data must be treated as untrusted. Validate via Pydantic before passing to LLM prompts.
- **No PII in Logs:** Never log invoice amounts, company names, or other commercially sensitive data at INFO level or above.

## Dependencies

- All dependencies must be declared in `pyproject.toml` with minimum version pins (e.g., `>=1.0`).
- Adding a new dependency requires justification — prefer stdlib or existing deps where possible.

## Testing

- **Testing:** Run tests using `pytest`.
- **Bug Fixing:** You MUST follow a reproduction-first strategy. Create a script in `tests/reproductions/repro_<issue>.py`, run it to prove the failure, fix the code, and run it again to prove success.
- Every new feature must have a corresponding test in `tests/`.
- **Unit tests** must mock all LLM calls and external APIs. Use `unittest.mock.AsyncMock` for async providers.
- **Integration tests** (marked with `@pytest.mark.integration`) may call live APIs but must be skippable via env vars.

## Domain & Architecture Routing (READ BEFORE MODIFYING)

Before working on specific areas, you MUST read the relevant sections of `DESIGN.md`:
- **If modifying the UI:** Read the "FastHTML UI Conventions" section.
- **If working on Origin/RAG logic:** Read the "Origin Module" section.
- **If working on Customs Valuation:** Read the "Valuation Module" section.
- **If adding a new LLM Feature or API:** Read the "Common Workflows" section.

## Common Workflows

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
- Conversational sub-stages collect: target market -> source country -> trade agreement -> manufacturing details -> BOM.
- Rules of origin are matched against the classified TARIC code.
- Chat uses `origin_decision_channel="chat_advisory"` and is a consultant workflow: advisory likely-qualifies answers must stay conditional on valid proof, exporter identifier, transport/non-alteration evidence, and retained records.
- Batch/declaration paths use strict `batch_filing` semantics: direct filing is blocked unless the deterministic PSR and `OriginClaimEvidencePack` are filing-ready.
- Never treat REX as proof by itself; it is exporter authorization/identifier evidence that must be paired with a valid statement on origin or origin declaration where applicable.

### Valuation Module
- Follows the UCC Article 70-74 method cascade: Transaction Value -> Identical Goods -> Similar Goods.
- `ValuationOrchestrator` coordinates: invoice analysis -> currency conversion (ECB) -> duty rate fetch (TARIC SOAP) -> duty calculation.
- Incoterms detection (CIF, FOB, EXW, etc.) drives the adjustment logic.

### Batch Processing
- Bulk classification from uploaded documents (PDF, Excel).
- OCR via Mistral for scanned documents.
- Rate limiting and chunking to respect LLM API quotas.
- Results exported as Excel with per-item classification details.

### FastHTML UI Conventions
- **Routing:** Use `@rt` decorator for defining endpoints. Follow a REST-like structure.
- **State Management:** Prefer server-side state (FastLite/SQLite) or standard FastHTML/Starlette sessions.
- **Interactivity:** Use HTMX for partial DOM updates. Key attributes: `hx-post`, `hx-target`, `hx-swap`, `hx-trigger`.
- **Polling:** Implement background status checks via HTMX polling (`hx-trigger="every 1s"`).
- **Styling:** Standard Bootstrap 5 classes, supplemented by `assets/styles.css`. Use FastHTML Python tags directly.

## Design System (DESIGN.md)

Refer to `DESIGN.md` for the full design specification. Key rules:
- **8px grid:** All margins and padding must be multiples of 8.
- **Color Palette:** Nav `#1E293B`, Canvas `#F8FAFC`, Surface `#FFFFFF`, Action Blue `#2563EB`.
- **Typography:** Inter/Segoe UI for UI, JetBrains Mono for codes.
- **AG Grid:** 48px row height, Slate-50 headers, Action Blue selection.
- **Chat:** User bubbles right-aligned Action Blue, Assistant bubbles left-aligned white.

## Git Worktrees

This repo uses git worktrees:
- `customs_automation/` - main checkout (typically the default branch)
- `batch-flow/` - worktree for batch processing branch
- `chat-flow/` - worktree for chat interface branch

When implementing a ticket, create the branch in the appropriate worktree based on which part of the codebase is being changed.

## Ticket Workflow

When implementing a ticket:

1. **Understand**: Read AGENTS.md and DESIGN.md. Identify the affected domain module. Determine the correct worktree.
2. **Branch**: Create a branch named `ticket-<id>` from the current worktree's base branch.
3. **Implement**: Follow all coding standards from AGENTS.md — async-first, strict typing, Pydantic models, Google docstrings, `get_llm_provider()` for LLM calls, no cross-module imports.
4. **Review**: Invoke @code-reviewer to review your implementation. Wait for its report and fix all issues.
5. **Test**: Run `pytest` from the project root. Fix any failures and re-run until all pass.
6. **PR**: Commit with a message like `ticket-<id>: <brief description>`. Push the branch. Create a PR with `gh pr create --title "ticket-<id>: <description>" --body "Closes #<id>"`.
7. **Cleanup**: After all tickets are implemented and their PRs are merged, delete the local and remote ticket branches:
   ```bash
   git branch -D ticket-<id>
   git push origin --delete ticket-<id>   # only if remote branch still exists
   git remote prune origin
   ```
