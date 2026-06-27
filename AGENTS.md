
````markdown
# AGENTS.md — Customs Automation Platform

## Product context

This repository powers a Customs Automation Platform for document-heavy customs workflows.

Current product direction:

Upload customs document packets → extract structured fields → detect missing or inconsistent information → normalize declaration lines → group lines by tariff candidate → support classification, valuation, origin, and TARIC/NTM review → export Excel/audit outputs for human review.

The product is human-in-the-loop. Never present AI output as final legal advice or autonomous filing. Prefer reviewable evidence, source provenance, confidence, missing-information flags, reviewer actions, and explicit audit trails.

The strongest current MVP wedge is:

- document extraction
- missing/incomplete document detection
- error/inconsistency checking
- tariff grouping
- Excel/audit export

## Core engineering principles

- Keep patches narrow and ticket-scoped.
- Do not refactor unrelated modules.
- Prefer deterministic pure functions for workflow logic.
- Add or update tests for every behavior change.
- Do not call real external APIs in unit tests.
- Do not call real LLM providers in tests unless the test is explicitly marked integration and skipped by default.
- Use existing architecture and models before creating new parallel systems.
- Preserve human review, provenance, auditability, and explicit uncertainty.

## Repo layout

Important directories:

- `app/` — FastHTML/FastAPI UI and routes.
- `src/customs_assistant/core/` — shared config, LLM providers, models, session, duty service, utilities.
- `src/customs_assistant/classification/` — TARIC classification, BTI/ECJ retrieval, classification decision logic.
- `src/customs_assistant/origin/` — origin and preferential-origin workflows.
- `src/customs_assistant/valuation/` — customs valuation workflows.
- `src/customs_assistant/batch/` — batch processing, document intelligence, declaration line normalization, decision pipeline, export, review workflow.
- `src/customs_assistant/batch/document_intelligence/` — OCR/document triage, document bundles, validation, review schemas, document facts.
- `src/customs_assistant/observability/` — product analytics and telemetry.
- `tests/` — unit, integration, regression, and workflow tests.
- `docs/` — product, design, architecture, roadmap, and ticket docs.

## Current roadmap priority

When implementing roadmap tickets, prefer this sequence of product value:

1. Golden packet fixtures and vertical acceptance tests.
2. Packet review summary and validation issue surfacing.
3. Batch job integration for packet review state.
4. Deterministic line grouping by tariff candidate.
5. Group classification summary and reviewer questions.
6. TARIC/NTM status and enrichment wiring.
7. Packet-review export DTO and Excel/audit workbook integration.
8. UI route or export route integration.
9. Pilot metrics and feedback.

Avoid building isolated DTOs that are not exposed through a test, job state, export object, or UI route.

## Architecture boundaries

### Shared code

Shared cross-domain code belongs in `core/`.

Use Pydantic models for cross-module contracts, persisted payloads, public API shapes, and export/audit contracts.

Local dicts are acceptable for internal transformations, workbook rows, test fixtures, JSON serialization helpers, and telemetry metadata when they do not leak across module boundaries as unstable contracts.

### LLM calls

Never call raw provider SDKs directly from domain logic.

Use the existing provider abstraction in:

`src/customs_assistant/core/llm_providers.py`

Use the existing configuration accessors in `core/config.py`, including the specific accessors already used by the repo, such as `get_config()`, `get_settings()`, `get_classification_config()`, and `get_valuation_config()`.

Do not read environment variables directly in domain logic.

### External APIs

External API clients should live in `core/` or the relevant domain boundary.

Runtime network/HTTP/LLM/database operations should be async or use the existing async wrapper pattern.

Do not introduce new live API calls in tests.

### Domain boundaries

- Classification logic should stay in `classification/` or declaration-classification batch adapters.
- Origin logic should stay in `origin/` or declaration-origin batch adapters.
- Valuation logic should stay in `valuation/` or declaration-valuation batch adapters.
- Document packet review, validation, OCR triage, line grouping, and export workflow belong in `batch/` and `batch/document_intelligence/`.
- Shared audit/provenance/config utilities belong in `core/`.

Do not import classification/origin/valuation domain internals into each other. Use shared models or batch adapter contracts.

## Product non-goals for now

Do not build:

- fully autonomous customs filing
- broad generic customs chatbot features
- new model-provider integrations
- new external API integrations
- XML export unless a ticket gives a specific schema
- origin-heavy workflows unless the ticket explicitly requires them
- UI polish before the workflow is testable
- fuzzy/semantic grouping unless explicitly requested and tested

## Security and data handling

- Never hardcode API keys.
- Never log API keys, access tokens, raw document text, invoice amounts, company names, addresses, or commercially sensitive data at INFO level or above.
- Avoid raw LLM payload logging. If debugging LLM prompts/responses, use redacted payloads and keep logs at DEBUG only.
- Treat uploaded documents, invoice data, supplier names, and product descriptions as untrusted input.
- Use Pydantic validation for public/cross-module data structures.
- Analytics and telemetry must be PII-safe and redacted.

## Coding standards

- Python 3.11+ type hints are required for public functions and new models.
- Prefer explicit return types.
- Avoid `Any` in new public contracts. If unavoidable, explain why.
- Use Pydantic `BaseModel` for stable workflow contracts.
- Keep pure builders deterministic and side-effect free.
- Public classes and public functions should have concise Google-style docstrings.
- Private helpers need docstrings only when behavior is non-obvious.
- Do not add production dependencies unless the ticket explicitly asks and includes justification.
- Prefer stdlib and existing dependencies.

## Error handling

- LLM response parsing must have robust fallback behavior where relevant.
- JSON parsing fallbacks should log a warning without leaking sensitive payloads.
- External API failures should become reviewable warnings/errors where possible, not silent success.
- Packet review workflows must prefer explicit statuses:
  - `ready`
  - `needs_review`
  - `blocked`
  - `not_checked` where a check has not run

Never treat missing enrichment or missing evidence as success.

## Testing rules

Default test environment:

```bash
CUSTOMS_USE_MOCK_LLM=true
````

Use targeted tests first:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/<target_test_file>.py -q
```

For central workflow changes, also run a relevant broader subset, for example:

```bash
CUSTOMS_USE_MOCK_LLM=true python -m pytest tests/ -q
```

Unit tests must not call live LLMs, live OCR providers, live TARIC endpoints, or external network APIs.

Integration tests may call live services only when:

* explicitly marked with `@pytest.mark.integration`
* skipped by default unless required environment variables are present
* clearly documented in the test

For bug fixes:

1. Add or update a failing test that reproduces the bug.
2. Run it and confirm failure.
3. Fix the bug.
4. Re-run and confirm success.

Use `tests/reproductions/repro_<issue>.py` only when a standalone reproduction script is helpful. Do not create reproduction scripts for ordinary feature tickets unless requested.

## Document-packet workflow expectations

For packet review, validation, grouping, export, and pilot tickets:

* Prefer synthetic golden fixtures over real customer documents.
* Do not commit raw customer documents.
* Fixture data must be anonymized or synthetic.
* Tests should cover:

  * happy path
  * review-required path
  * blocked path
  * deterministic ordering
  * empty optional sections
  * no-live-API behavior
* Workflow outputs should preserve:

  * issue IDs
  * field keys
  * document/page references
  * evidence snippets where safe
  * suggested reviewer actions
  * group IDs and member line IDs
  * audit metadata
  * explicit not-checked state

## FastHTML UI rules

Before modifying UI, inspect the relevant `app/` routes and `DESIGN.md`.

Use existing FastHTML conventions:

* `@rt` routes
* HTMX partial updates
* server-side state where possible
* Bootstrap 5 classes plus `assets/styles.css`
* no large frontend framework additions unless explicitly requested

Follow the design system in `DESIGN.md` for spacing, colors, typography, tables, and chat-like surfaces.

## Domain notes

### Classification

* Use existing `TARICClassifier` and declaration classification workbench contracts.
* Do not bypass existing BTI/ECJ/reasoning/audit mechanisms.
* Classification recommendations must remain reviewable and evidence-backed.
* Human reviewer approval or override must be explicit and auditable.

### Origin

* Chat/advisory origin answers are conditional.
* Batch/declaration origin paths must remain strict.
* Do not treat REX as proof by itself; it is exporter authorization/identifier evidence and must be paired with a valid statement on origin or origin declaration where applicable.

### Valuation

* Preserve UCC Article 70–74 method cascade behavior.
* Do not mix valuation logic into classification reasoning.
* Incoterms, freight, insurance, currency, and duty calculation belong in valuation/declaration valuation workflows.

### Batch and document intelligence

* `DocumentBundle` and document validation are authoritative for multi-document packet workflows.
* Do not create parallel validation systems if existing `DocumentValidationEngine` can be adapted.
* OCR quality warnings, primary invoice issues, missing facts, conflicts, and certificate issues should become reviewable packet issues.
* Review corrections must preserve auditability and should re-run validation where relevant.

## Codex ticket workflow

For each ticket:

1. Read the ticket fully.
2. Identify the smallest implementation surface.
3. Inspect listed files first.
4. Add or update targeted tests before or alongside implementation.
5. Keep changes narrow.
6. Do not add unrelated refactors.
7. Run the required targeted test command.
8. Run broader tests only when the touched area justifies it.
9. Review the diff for regressions, data leaks, and scope creep.
10. Report changed files, behavior, tests, commands, results, and limitations.

Only create branches, commits, pushes, or PRs when the user or ticket explicitly asks for that workflow.

If branch/PR workflow is requested:

```bash
git checkout -b ticket-<id>
# implement and test
git status
git add <files>
git commit -m "ticket-<id>: <brief description>"
git push -u origin ticket-<id>
gh pr create --title "ticket-<id>: <description>" --body "Closes #<id>"
```

Do not delete branches unless explicitly asked.

## Done means

A ticket is done only when:

* The requested behavior is implemented.
* Tests were added or updated.
* Required targeted tests pass.
* No live external services were called in unit tests.
* The patch is narrow and scoped.
* Sensitive data is not logged.
* New public contracts are typed and documented.
* The final response includes:

  * files changed
  * behavior implemented
  * tests added/updated
  * exact commands run
  * command results
  * limitations or follow-up recommendations

## When unsure

If a product or legal/compliance behavior is ambiguous, do not guess silently.

Prefer:

* preserving existing behavior
* adding explicit review-required status
* returning not-checked instead of success
* asking for clarification before broad changes

````