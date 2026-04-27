"""Lint-style test: ensure legacy OriginEngine.query() is not used
from conversation.py (only the proper engine.determine_origin() should be).
"""

import ast
import pytest


def _read_source(path: str) -> ast.AST:
    with open(path, encoding="utf-8") as f:
        return ast.parse(f.read())


def test_no_query_call_in_conversation():
    """Assert that OriginEngine.query() is never called in conversation.py.
    
    The conversation handler must use origin_conversation.handle_turn()
    which calls OriginEngine.determine_origin() (the full state-machine
    flow), not the legacy query() shortcut.
    """
    tree = _read_source(
        "src/customs_assistant/core/conversation.py"
    )
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "query"
        ):
            pytest.fail(
                f"OriginEngine.query() found at line {node.lineno} in "
                f"conversation.py — use engine.determine_origin() instead"
            )


def test_no_run_origin_determination():
    """Assert the legacy _run_origin_determination method has been removed."""
    tree = _read_source(
        "src/customs_assistant/core/conversation.py"
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_run_origin_determination":
            pytest.fail(
                "Legacy _run_origin_determination() still exists in conversation.py"
            )
