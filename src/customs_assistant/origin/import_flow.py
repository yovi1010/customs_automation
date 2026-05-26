"""Deterministic import-flow labels for origin decisions."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from customs_assistant.core.models import OriginFlowResult


def import_flow_step(result: OriginFlowResult) -> str:
    """Return the deterministic import-flow step represented by a result.

    Args:
        result: Origin flow result from the import path.

    Returns:
        Stable flow-step label for metrics and tests.
    """

    if result.trade_direction != "import":
        return "not_import"
    if result.next_field:
        return f"ask_{result.next_field}"
    return result.status
