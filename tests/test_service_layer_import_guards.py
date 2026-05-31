"""Import guard tests for chat and batch service-layer routing."""

from __future__ import annotations

import ast
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_IMPORTS = {
    "customs_assistant.origin.engine",
    "customs_assistant.valuation.orchestrator",
}
ADAPTER_FILES = [
    PROJECT_ROOT / "src" / "customs_assistant" / "core" / "conversation.py",
    PROJECT_ROOT / "src" / "customs_assistant" / "core" / "session.py",
    PROJECT_ROOT / "src" / "customs_assistant" / "batch" / "classification.py",
    PROJECT_ROOT / "src" / "customs_assistant" / "batch" / "origin.py",
    PROJECT_ROOT / "src" / "customs_assistant" / "batch" / "valuation.py",
    PROJECT_ROOT / "src" / "customs_assistant" / "batch" / "declaration_valuation.py",
    PROJECT_ROOT / "src" / "customs_assistant" / "valuation" / "declaration_worksheet.py",
]


def test_chat_and_batch_adapters_do_not_import_raw_engines() -> None:
    """Adapters must consume origin and valuation through core services."""

    violations: list[str] = []
    for path in ADAPTER_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in FORBIDDEN_IMPORTS:
                violations.append(f"{path.relative_to(PROJECT_ROOT)} imports {node.module}")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in FORBIDDEN_IMPORTS:
                        violations.append(f"{path.relative_to(PROJECT_ROOT)} imports {alias.name}")

    assert violations == []
