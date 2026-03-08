# Gemini CLI Project Context: Customs Assistant

This repository is an AI-powered customs automation platform. It handles TARIC classification, origin determination, and customs valuation using a multi-provider LLM approach and RAG.

## 🏗️ Architectural Core

- **Modular Domain Design**: Logic is strictly separated into `classification`, `origin`, and `valuation`.
- **Centralized Configuration**: All LLM settings, providers, and system parameters are managed in `src/customs_assistant/core/config.py`. Use `get_config()` to access settings.
- **Provider Abstraction**: LLM calls are abstracted through `src/customs_assistant/core/llm_providers.py`. Never call raw API clients (like `openai.ChatCompletion`) directly in domain logic.
- **Type Safety**: Pydantic models (in `src/customs_assistant/core/models.py`) are used for all data exchange.

## 🛠️ Coding Standards

- **Strict Typing**: Use Python 3.11+ type hints for all function signatures and variable declarations.
- **Asynchronous First**: Most domain logic and I/O (LLM calls, database queries) must be `async`.
- **Pydantic Models**: Define all data structures using `BaseModel`. Prefer `Field` for descriptions and validation.
- **Docstrings**: All classes and public methods must have Google-style docstrings.
- **Logging**: Use the standard `logging` module. Prefer `logger.debug` for raw LLM inputs/outputs and `logger.info` for high-level flow transitions.
- **Error Handling**: Implement robust parsing fallbacks for LLM responses (see `TARICClassifier._parse_response` for a pattern).

## 🤖 LLM & Prompt Engineering

- **Structured Output**: Always request JSON output from LLMs and use `json_mode=True` in provider calls.
- **System Prompts**: Keep system prompts in uppercase constants at the top of the module (e.g., `CLASSIFICATION_SYSTEM_PROMPT`).
- **Prompt Templating**: Use `.format()` or f-strings for prompt templates. Ensure templates are clear and contain explicit instructions for the LLM.
- **Multi-Provider Support**: Ensure logic works across OpenAI, Anthropic, and Google Gemini. Test with different models if making prompt changes.

## 🧪 Testing Mandates

- **Reproduction First**: Before fixing a bug, create a reproduction script or a new test case in `tests/`.
- **Async Tests**: Use `pytest-asyncio` for testing async components.
- **Integration Tests**: New features must include integration tests that verify the end-to-end flow (e.g., `tests/test_classifier.py`).
- **Mocking**: Mock LLM calls in unit tests to save cost and ensure determinism, but provide integration tests for live verification.

## 📂 Project Structure Refresher

- `src/customs_assistant/core/`: Foundation (Config, Models, LLM Providers).
- `src/customs_assistant/classification/`: TARIC logic, BTI/ECJ search.
- `src/customs_assistant/valuation/`: Duty rates, invoice extraction, currency services.
- `src/customs_assistant/app/`: Dash/FastAPI frontend and API.
- `data/`: Reference data (HS/CN notes, local indices).
- `tests/`: Comprehensive test suite.

## 🚀 Common Workflows

- **Adding a new LLM task**:
  1. Add model config to `CustomsConfig` in `core/config.py`.
  2. Define Pydantic models for the response in `core/models.py`.
  3. Create a new module in the relevant domain folder.
  4. Implement logic using `get_llm_provider()`.
- **Updating TARIC Logic**:
  - Always check `src/customs_assistant/valuation/duty_service.py` if validation of codes is required.
