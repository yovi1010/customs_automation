"""Reproduce Bulgarian Method A leaks and chat scroll target regression."""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
for path in (ROOT_DIR, SRC_DIR):
    path_text = str(path)
    if path_text not in sys.path:
        sys.path.insert(0, path_text)

from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.models import MethodAEligibilityFacts
from customs_assistant.valuation.eligibility import evaluate_method_a_eligibility
from customs_assistant.valuation.models import ValuationInput


def test_sale_for_export_only_does_not_request_optional_article_70_facts() -> None:
    """Sale-for-export context alone should not require every optional Method A fact."""

    decision = evaluate_method_a_eligibility(
        ValuationInput(
            base_price=Decimal("10000"),
            currency="EUR",
            invoice_date=date(2026, 6, 12),
            method_a_eligibility=MethodAEligibilityFacts(
                sale_for_export_to_eu_confirmed=True,
            ),
        ),
        strict=True,
    )

    assert decision.status == "eligible"
    assert decision.missing_information == []


def test_bg_article_70_prompt_is_localized_and_explained() -> None:
    """Combined Method A blocker text should not leak English in Bulgarian mode."""

    handler = ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )
    prompt = handler._valuation_structural_prompt(
        ValueError(
            "Confirm whether buyer disposition/use restrictions exist before filing Method A. "
            "Confirm whether sale conditions with indeterminable value are present before filing Method A. "
            "Confirm whether resale proceeds accrue to the seller before filing Method A."
        ),
        "bg",
    )

    assert "Confirm whether" not in prompt
    assert "buyer disposition" not in prompt
    assert "indeterminable value" not in prompt
    assert "resale proceeds" not in prompt
    assert "Метод A" in prompt
    assert "ограничения" in prompt


def test_chat_autoscroll_targets_latest_child_not_old_form() -> None:
    """Auto-scroll should not jump back to an older valuation form."""

    source = (ROOT_DIR / "app" / "pages" / "chat" / "fasthtml_routes.py").read_text(encoding="utf-8")

    assert "var target = chatArea.lastElementChild;" in source
    assert "querySelectorAll('.vibe-rich-chat-component')" not in source


if __name__ == "__main__":
    test_sale_for_export_only_does_not_request_optional_article_70_facts()
    test_bg_article_70_prompt_is_localized_and_explained()
    test_chat_autoscroll_targets_latest_child_not_old_form()
