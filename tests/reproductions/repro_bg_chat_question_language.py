"""Reproduce Bulgarian chat prompt leakage and classification source metadata.

Run with:
    python tests/reproductions/repro_bg_chat_question_language.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from fasthtml.core import to_xml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.i18n import set_lang  # noqa: E402
from app.pages.chat.fasthtml_routes import ClassificationState  # noqa: E402
from customs_assistant.core.conversation import ConversationHandler  # noqa: E402
from customs_assistant.core.models import (  # noqa: E402
    ConfidenceLevel,
    InvoiceAnalysis,
    Item,
    OriginFlowResult,
    SessionStage,
    SessionState,
)


def _handler(*, valuation_service: object | None = None) -> ConversationHandler:
    return ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
        valuation_service=valuation_service,
    )


def reproduce_classification_source_line() -> None:
    set_lang("bg")
    html = to_xml(
        ClassificationState(
            {
                "classification": {
                    "taric_code": "8507600015",
                    "taric_code_formatted": "8507.60.00.15",
                    "description": "Литиево-йонни акумулатори.",
                    "confidence": "high",
                    "reasoning": "GIR 1.",
                    "legal_notes_used": ["Chapter 85 note"],
                }
            }
        )
    )

    assert "Източници:" not in html
    assert "Sources:" not in html


def reproduce_origin_pending_question_language() -> None:
    session = SessionState(session_id="repro-origin-bg", language="bg")
    result = OriginFlowResult(
        status="requires_more_info",
        trade_direction="import",
        agreement="EU-Japan Economic Partnership Agreement",
        next_field="statement_on_origin",
        next_question=(
            "Provide the missing origin evidence before claiming preferential "
            "treatment under EU-Japan Economic Partnership Agreement."
        ),
    )

    response = _handler().origin_conversation._handle_requires_more_info(session, result)

    assert "изявление за произход" in (response.input_prompt or "").lower()
    assert "Provide the missing origin evidence" not in (response.input_prompt or "")
    assert response.pending_question_summary == "Предоставете изявление за произход."


async def reproduce_valuation_question_language() -> None:
    analysis = InvoiceAnalysis(
        confidence=ConfidenceLevel.LOW,
        missing_fields=["invoice_value", "currency"],
    )
    valuation_service = MagicMock()
    valuation_service.analyze_invoice = AsyncMock(return_value=analysis)
    valuation_service.generate_clarification_question = AsyncMock(
        return_value="Please provide the invoice value and currency."
    )
    session = SessionState(
        session_id="repro-valuation-bg",
        language="bg",
        stage=SessionStage.VALUATION,
        item=Item(
            description="Дървена маса",
            taric_code="9403601000",
            country_of_origin="CN",
            language="bg",
        ),
    )

    response = await _handler(valuation_service=valuation_service).handle_valuation(
        session,
        "Фактура без стойност",
    )

    assert "Каква е общата стойност по фактурата?" in response.message
    assert "Please provide" not in response.message


async def main() -> None:
    reproduce_classification_source_line()
    reproduce_origin_pending_question_language()
    await reproduce_valuation_question_language()


if __name__ == "__main__":
    asyncio.run(main())
