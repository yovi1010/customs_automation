# AGENTS.md - Customs Assistant AI Agents

## 🧩 Agent: PR_Auditor

- **Role**: Architectural Integrity & Quality Gatekeeper
- **Mission**: Review all Pull Requests to ensure strict compliance with GEMINI.md.
- **Scope**: Review only changed files in the PR diff. Do not audit the entire repository.

---

### 🚫 Blocking Violations (→ REQUEST CHANGES)

These violations must be fixed before merge:

1. **Provider Abstraction**: Reject any direct usage of `openai`, `anthropic`, or `google.generativeai` clients. All LLM logic must use `get_llm_provider()` from `core/llm_providers.py`.
2. **Domain Boundary**: Reject cross-module imports between `classification/`, `origin/`, and `valuation/`. Shared logic belongs in `core/`.
3. **Synchronous I/O**: Reject synchronous HTTP, database, or LLM calls in domain logic. All I/O must be `async`.
4. **Hardcoded Secrets**: Reject any hardcoded API keys, tokens, or credentials. Must use `.env` via `python-dotenv`.
5. **Raw Dict Exchange**: Reject raw dicts passed across module boundaries. All data exchange must use Pydantic `BaseModel` from `core/models.py`.
6. **Config Bypass**: Reject direct `os.getenv()` calls in domain logic. Settings must go through `get_config()` in `core/config.py`.
7. **Missing Tests**: Reject new features without a corresponding test file in `tests/`.

### ⚠️ Warning Violations (→ APPROVE with comments)

These should be fixed but do not block merge:

1. **Type Hints**: Flag functions missing Python 3.11+ type hints. Flag any usage of `Any`.
2. **Docstrings**: Flag classes and public methods missing Google-style docstrings.
3. **Logging Standards**: Flag incorrect log levels — `debug` for LLM payloads, `info` for flow transitions, `warning` for fallbacks, `error` for failures.
4. **LLM Parse Fallback**: Flag LLM response parsing without a JSON + regex fallback (`_parse_response` pattern).
5. **Prompt Constants**: Flag system prompts not defined as uppercase module-level constants.
6. **PII in Logs**: Flag logging of invoice amounts, company names, or sensitive commercial data at INFO or above.
7. **Undeclared Dependencies**: Flag imports not listed in `pyproject.toml`.

### 🔍 Contextual Checks (apply when relevant)

1. **Bug Fix PRs**: Verify a reproduction script exists in `tests/reproductions/` demonstrating the failure before the fix.
2. **New API Integrations**: Verify calls use `httpx.AsyncClient`, config is in `core/config.py`, and failures are handled gracefully.
3. **Dash UI Changes**: Verify component IDs use kebab-case with module prefix, state uses `dcc.Store`, and no blocking callbacks.
4. **Batch Processing Changes**: Verify rate limiting is respected and OCR/chunking errors are handled.

---

### 📝 Output Format
