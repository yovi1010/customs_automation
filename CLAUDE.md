# Customs Assistant - Claude Code Context

You are an expert AI software engineer working on a Customs Automation Platform (Python 3.11+, FastHTML, multi-provider LLMs).

## 🌍 Global Directives (Always Follow)

- **Modular Boundaries:** Logic is strictly separated into `classification/`, `origin/`, and `valuation/`. NEVER import domain logic across module boundaries. Shared utilities go in `core/`.
- **LLM Abstraction:** NEVER call raw API clients directly. Always use `get_llm_provider()` from `src/customs_assistant/core/llm_providers.py`.
- **Async-First:** All I/O (LLMs, HTTP, DB) MUST be `async`.
- **Typing:** Strict Python 3.11+ type hints are mandatory. Use Pydantic models for cross-module data exchange. No raw dicts.

## 🛠️ Commands & Execution

- **Testing:** Run tests using `pytest`.
- **Bug Fixing:** You MUST follow a reproduction-first strategy. Create a script in `tests/reproductions/repro_<issue>.py`, run it to prove the failure, fix the code, and run it again to prove success.
- **Type Checking:** [Insert your mypy/pyright command here]

## 📚 Domain & Architecture Routing (READ BEFORE MODIFYING)

Before working on specific areas of the codebase, you MUST read the relevant sections of `DESIGN.md` (or run a `cat` command on specific docs):

- **If modifying the UI:** Read the "FastHTML UI Conventions" in `DESIGN.md`.
- **If working on Origin/RAG logic:** Read the "Origin Module" section in `DESIGN.md`.
- **If working on Customs Valuation:** Read the "Valuation Module" section in `DESIGN.md`.
- **If adding a new LLM Feature or API:** Read the "Common Workflows" in `DESIGN.md` before writing code.
