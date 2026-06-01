"""Regression coverage for Bulgarian degraded-state readiness."""

# ruff: noqa: RUF001

from __future__ import annotations

import ast
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from customs_assistant.batch.classification import BatchClassifier
from customs_assistant.batch.models import BatchJob, ProcessedLineItem
from customs_assistant.batch.valuation import _taric_measures_url
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.conversation import ConversationHandler
from customs_assistant.core.duty_service import DutyResult
from customs_assistant.core.models import (
    ClassificationResult,
    ClassificationTurnIntent,
    ConfidenceLevel,
    Item,
    OriginRequest,
    SessionState,
    ValuationResult,
)
from customs_assistant.origin.engine import OriginEngine
from customs_assistant.origin.non_preferential_lite import determine_non_preferential_origin
from customs_assistant.valuation.models import ValuationInput
from customs_assistant.valuation.orchestrator import ValuationOrchestrator

ROOT = Path(__file__).resolve().parents[1]


def _locale_key(locale: dict[str, object], dotted_key: str) -> object | None:
    """Return a nested locale value."""

    current: object = locale
    for part in dotted_key.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _classifier() -> TARICClassifier:
    """Return a classifier with external search dependencies patched."""

    with (
        patch("customs_assistant.classification.classifier.BTISearchEngine"),
        patch("customs_assistant.classification.classifier.ECJSearchEngine"),
    ):
        return TARICClassifier(llm_provider=MagicMock())


def _conversation_handler() -> ConversationHandler:
    """Return a conversation handler with mocked collaborators."""

    return ConversationHandler(
        classifier=MagicMock(),
        ecj_search=MagicMock(),
        origin_engine=MagicMock(),
        valuation_orchestrator=MagicMock(),
        context_extractor=MagicMock(),
        response_formatter=MagicMock(),
    )


def test_locale_contains_degraded_state_keys() -> None:
    """Locale files include explicit keys for degraded UI and fallback states."""

    required_keys = {
        "btn.back",
        "header.clear_session_confirm",
        "feedback.invalid_data",
        "batch.empty_queue",
        "chat.missing_message",
        "classification.parser_fallback_clarification",
        "classification.deterministic_followup_missing_result",
        "classification.deterministic_followup_unsupported",
        "classification.deterministic_followup_no_comparison_evidence",
        "classification.deterministic_followup_current_result",
        "valuation.failed",
        "valuation.invoice_analysis_failed",
        "valuation.relationship_assessment_failed",
        "valuation.missing_data_failed",
        "origin.failure_fallback",
        "origin.no_hs_fallback",
    }

    for locale_name in ("en", "bg"):
        locale = json.loads((ROOT / "app" / "locales" / f"{locale_name}.json").read_text(encoding="utf-8"))
        missing = sorted(key for key in required_keys if _locale_key(locale, key) is None)
        assert missing == []


def test_app_main_uses_localized_chrome_and_error_strings() -> None:
    """FastHTML routes should not retain hardcoded degraded-state UI chrome."""

    source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")

    assert '"Back"' not in source
    assert "Are you sure you want to clear your current progress" not in source
    assert '"Invalid feedback data"' not in source
    assert '"No files in queue"' not in source
    assert '"Message not found"' not in source
    assert '"Error: No user message found to process."' not in source


def test_web_entrypoints_pass_current_language_to_sensitive_workflows() -> None:
    """Web routes should pass get_lang() into language-sensitive workflow calls."""

    tree = ast.parse((ROOT / "app" / "main.py").read_text(encoding="utf-8"))
    sensitive_call_names = {
        "process_message",
        "submit_job",
        "classify_pages",
        "enrich_bundle",
    }
    calls_by_name: dict[str, list[ast.Call]] = {name: [] for name in sensitive_call_names}

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and node.func.attr in calls_by_name:
            calls_by_name[node.func.attr].append(node)

    missing_names = sorted(name for name, calls in calls_by_name.items() if not calls)
    assert missing_names == []

    for name, calls in calls_by_name.items():
        for call in calls:
            language_keywords = [kw.value for kw in call.keywords if kw.arg == "language"]
            assert language_keywords, f"{name} call is missing a language keyword"
            assert any(
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
                and value.func.id == "get_lang"
                for value in language_keywords
            ), f"{name} call does not pass language=get_lang()"


def test_classifier_regex_fallback_reads_bulgarian_labels() -> None:
    """Malformed LLM responses should recover codes and Bulgarian descriptions."""

    result = _classifier()._parse_response(
        "TARIC код: 9403601000\nОписание: Дървена маса\nОбосновка: основен материал дърво",
        language="bg",
    )

    assert result.taric_code == "9403601000"
    assert result.description == "Дървена маса"
    assert result.confidence == ConfidenceLevel.LOW


def test_classifier_complete_parse_failure_uses_bulgarian_clarification() -> None:
    """Parser failures with no code should ask for details in Bulgarian."""

    result = _classifier()._parse_response("Няма валиден код в този отговор.", language="bg")

    assert result.needs_clarification
    assert "детайли" in (result.clarification_question or "").lower()
    assert "Could you provide" not in (result.clarification_question or "")


def test_classifier_json_clarification_default_uses_bulgarian() -> None:
    """Clarification JSON without a question should use localized default copy."""

    result = _classifier()._parse_response('{"needs_clarification": true}', language="bg")

    assert result.needs_clarification
    assert "детайли" in (result.clarification_question or "").lower()
    assert "Please provide" not in (result.clarification_question or "")


@pytest.mark.asyncio
async def test_classifier_regulatory_warning_lookup_receives_bulgarian_language() -> None:
    """Classification enrichment should pass item.language into TARIC warnings."""

    provider = MagicMock()
    provider.generate = AsyncMock(
        return_value=json.dumps(
            {
                "taric_code": "9403601090",
                "description": "Дървена маса",
                "confidence": "high",
                "reasoning": "Класификация като дървена мебел.",
                "alternatives": [],
                "legal_notes_used": [],
                "needs_clarification": False,
            }
        )
    )
    classifier = _classifier()
    classifier.llm = provider
    classifier.context_engine.get_classification_context = AsyncMock(return_value="")
    classifier.bti_search.search_by_code = MagicMock(return_value=[])
    classifier.ecj_search.search = AsyncMock(return_value=[])
    classifier.duty_service.check_declarable = AsyncMock(return_value=True)
    classifier.duty_service.get_regulatory_warnings = MagicMock(return_value=[])

    await classifier.classify(
        Item(
            description="Дървена маса за трапезария",
            country_of_origin="CN",
            language="bg",
        )
    )

    classifier.duty_service.get_regulatory_warnings.assert_called_once_with(
        "9403601090",
        "CN",
        language="bg",
    )


def test_deterministic_classification_followup_uses_bulgarian() -> None:
    """LLM-unavailable classification follow-up stays in the session language."""

    session = SessionState(
        session_id="bg-followup",
        language="bg",
        classification=ClassificationResult(
            taric_code="9403601000",
            taric_code_formatted="9403.60.10.00",
            description="Дървена маса",
            confidence=ConfidenceLevel.HIGH,
            reasoning="Класифицира се като дървена мебел.",
        ),
    )

    response = _conversation_handler()._deterministic_classification_followup(
        session,
        "Защо?",
        ClassificationTurnIntent(turn_type="result_question"),
        [],
    )

    assert "Текущият резултат" in response
    assert "The current result" not in response


def test_deterministic_classification_followup_missing_result_uses_bulgarian() -> None:
    """Missing-result fallback also stays localized."""

    session = SessionState(session_id="bg-missing", language="bg")

    response = _conversation_handler()._deterministic_classification_followup(
        session,
        "Защо?",
        ClassificationTurnIntent(turn_type="result_question"),
        [],
    )

    assert "Нужен ми е резултат" in response
    assert "I need" not in response


@pytest.mark.asyncio
async def test_valuation_exception_fallbacks_use_bulgarian() -> None:
    """Valuation invoice and relationship fallbacks should respect language='bg'."""

    provider = MagicMock()
    provider.generate_json = AsyncMock(side_effect=RuntimeError("provider down"))
    orchestrator = ValuationOrchestrator(llm_provider=provider)

    analysis = await orchestrator.analyze_invoice("Фактура", language="bg")
    assert analysis.missing_fields == ["Анализът на фактурата е неуспешен"]

    assessment = await orchestrator.assess_relationship_justification("Свързани дружества", language="bg")
    assert assessment["reasoning"] == "Оценката е неуспешна поради грешка. Приема се свързаност като предпазна мярка."


@pytest.mark.asyncio
async def test_origin_exception_fallback_uses_bulgarian() -> None:
    """Non-preferential origin exception fallback should localize explanation."""

    provider = MagicMock()
    provider.generate = AsyncMock(side_effect=RuntimeError("provider down"))

    with patch("customs_assistant.origin.non_preferential_lite.get_llm_provider", return_value=provider):
        result = await determine_non_preferential_origin(
            product_description="Дървена маса",
            hs_code="9403",
            manufacturing_description="Производство в България",
            language="bg",
        )

    assert "не можа да бъде определен" in result.explanation
    assert "could not be determined" not in result.explanation


@pytest.mark.asyncio
async def test_batch_origin_no_hs_fallback_uses_bulgarian() -> None:
    """Batch origin fallback after classification failure should be localized."""

    assistant = MagicMock()
    assistant.classifier.classify = AsyncMock(
        return_value=ClassificationResult(
            taric_code="",
            taric_code_formatted="",
            description="",
            confidence=ConfidenceLevel.LOW,
            reasoning="Няма код.",
            needs_clarification=True,
        )
    )
    classifier = BatchClassifier(assistant=assistant)

    item = await classifier.classify_item(
        ProcessedLineItem(line_number=1, description="Дървена маса"),
        job=BatchJob(job_id="bg", language="bg", check_origin=True),
    )

    assert "Произходът не можа да бъде определен" in (item.origin_reasoning or "")
    assert "Origin could not be determined" not in (item.origin_reasoning or "")


def test_taric_measure_links_accept_bulgarian_language() -> None:
    """User-facing TARIC links should derive language from the workflow language."""

    assert _taric_measures_url("9403601000", language="bg") is not None
    assert "Lang=bg" in (_taric_measures_url("9403601000", language="bg") or "")


@pytest.mark.asyncio
async def test_valuation_duty_lookup_and_source_reference_use_bulgarian() -> None:
    """Valuation duty enrichment should pass language into TARIC source URLs."""

    duty_service = MagicMock()
    duty_service.get_duty_rate_with_warnings = AsyncMock(
        return_value=DutyResult(rate=5.0, warnings=[])
    )
    orchestrator = ValuationOrchestrator(
        calculator=MagicMock(),
        historical_repo=MagicMock(),
        duty_service=duty_service,
        llm_provider=AsyncMock(),
    )
    result = await orchestrator._enrich_with_duty(
        ValuationResult(
            transaction_value=Decimal("1000"),
            currency="EUR",
            customs_value=Decimal("1000"),
            valuation_method="Method A - Transaction Value",
            notes=[],
        ),
        Item(
            description="Дървена маса",
            taric_code="9403601000",
            country_of_origin="CN",
            language="bg",
        ),
        ValuationInput(
            base_price=Decimal("1000"),
            currency="EUR",
            invoice_date=date(2026, 5, 1),
        ),
    )

    duty_service.get_duty_rate_with_warnings.assert_awaited_once_with(
        "9403601000",
        "CN",
        language="bg",
    )
    assert result.landed_cost_confidence is not None
    assert "Lang=bg" in (result.landed_cost_confidence.duty_rate_source.source_reference or "")


@pytest.mark.asyncio
async def test_origin_engine_outer_non_pref_fallback_uses_bulgarian() -> None:
    """Origin engine wrapper fallback should stay localized when lite origin raises."""

    with patch("customs_assistant.origin.engine.get_llm_provider", return_value=MagicMock()):
        engine = OriginEngine(db_path=":memory:")
    request = OriginRequest(
        hs_code="9403",
        trade_direction="import",
        partner_country="CN",
        manufacturing_description="Производство в България",
        language="bg",
    )

    with patch(
        "customs_assistant.origin.engine.determine_non_preferential_origin",
        new=AsyncMock(side_effect=RuntimeError("provider down")),
    ):
        result = await engine._run_non_pref_alongside(request, "import")

    assert "не можа да бъде определен" in result.explanation
    assert "could not be determined" not in result.explanation
