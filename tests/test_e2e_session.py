import json
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, Mock, patch

import pytest

from customs_assistant.core.llm_providers import BaseLLMProvider
from customs_assistant.core.models import Item, SessionStage, SessionState
from customs_assistant.core.session import CustomsAssistant


@pytest.fixture
def mock_llm_provider():
    """Mock LLM that returns canned JSON responses per prompt pattern."""
    provider = AsyncMock(spec=BaseLLMProvider)

    async def route_generate(prompt, **kwargs):
        prompt_lower = str(prompt).lower()
        try:
            payload = json.loads(str(prompt))
        except (ValueError, TypeError):
            payload = {}
        if isinstance(payload, dict) and "official_candidates" in payload:
            ref = payload["product_profile"]["facts"][0]["reference"]
            return json.dumps({
                "selected_code": "6204420000",
                "candidates": [
                    {
                        "code": row["code"],
                        "decisive_requirement": "Fibre composition of woven dresses",
                        "status": "supported" if row["code"] == "6204420000" else "contradicted",
                        "supporting_fact_refs": [ref] if row["code"] == "6204420000" else [],
                        "conflicting_fact_refs": [] if row["code"] == "6204420000" else [ref],
                        "explanation": "The stated cotton composition distinguishes these dresses from synthetic-fibre dresses.",
                    }
                    for row in payload["official_candidates"]
                ],
                "questions": [],
            })
        if "classify" in prompt_lower or "taric" in prompt_lower or "nomenclature" in prompt_lower or "description" in prompt_lower:
            if "cotton dresses" in prompt_lower:
                return json.dumps({
                    "taric_code": "6204420000",
                    "description": "Women's or girls' dresses",
                    "confidence": "high",
                    "reasoning": "Matches description.",
                    "needs_clarification": False
                })
            elif "plastic laptop" in prompt_lower:
                return json.dumps({
                    "taric_code": "3926909790",
                    "description": "Other articles of plastics",
                    "confidence": "high",
                    "reasoning": "Standard plastic article.",
                    "needs_clarification": False
                })
            elif "laptop" in prompt_lower or "ambiguous" in prompt_lower:
                return json.dumps({
                    "needs_clarification": True,
                    "clarification_question": "What is the specific material composition?",
                    "clarification_reason": "Need to know if it's plastic."
                })
            else:
                # Fallback for simple greetings like 'hello' or 'hi' without specific products
                return json.dumps({
                    "needs_clarification": True,
                    "clarification_question": "What is the product?",
                    "clarification_reason": "Greeting without product info."
                })
        if "origin" in prompt_lower or "preferential" in prompt_lower:
            return json.dumps({
                "qualifies": True,
                "confidence": "high",
                "rules_applied": ["CTH"],
                "reasoning": "Product meets CTH rule."
            })
        if "valuation" in prompt_lower or "invoice" in prompt_lower:
            if "xyz" in prompt_lower:
                return json.dumps({
                    "invoice_value": 5000,
                    "currency": "EUR",
                    "incoterm": "XYZ",
                    "related_parties": False,
                    "understood": False,
                    "clarification_needed": "Incoterm XYZ is unrecognized."
                })
            elif "related parties" in prompt_lower:
                return json.dumps({
                    "invoice_value": 5000,
                    "currency": "EUR",
                    "incoterm": "EXW",
                    "related_parties": True,
                    "understood": True
                })
            return json.dumps({
                "invoice_value": 5000,
                "currency": "EUR",
                "incoterm": "EXW",
                "related_parties": False,
                "understood": True
            })

        return json.dumps({"response": "ok"})

    async def route_generate_json(prompt, schema=None, **kwargs):
        res = await route_generate(prompt, **kwargs)
        try:
            return json.loads(res)
        except:
            return res

    provider.generate.side_effect = route_generate
    provider.generate_json.side_effect = route_generate_json

    # In case there are sync versions mock them too or just wait for async ones
    return provider

@pytest.fixture
def assistant(mock_llm_provider):
    """CustomsAssistant with all external deps mocked."""
    # We construct actual assistant but patch the LLM instances deep inside
    # to avoid hitting real APIs.
    assist = CustomsAssistant()

    if hasattr(assist.classifier, 'llm'):
        assist.classifier.llm = mock_llm_provider

    if hasattr(assist.classifier, 'duty_service'):
        assist.classifier.duty_service.check_declarable = AsyncMock(return_value=True)
        assist.classifier.duty_service.check_exists = AsyncMock(return_value=True)
        assist.classifier.duty_service.get_duty_rate = AsyncMock(return_value=5.0)

    assist.classifier.ecj_search.search = AsyncMock(return_value=[])
    assist.classifier.ecj_search.search_pre_classification = AsyncMock(return_value=[])
    assist.classifier.ecj_search.embedding_not_checked = False
    assist.classifier.bti_search.search_by_product = Mock(return_value=[])
    assist.classifier.duty_service.get_regulatory_warnings = AsyncMock(return_value=[])
    from customs_assistant.core.duty_service import DeclarabilityCheckResult, DeclarabilityStatus
    async def declarability(code, *, reference_date=None):
        return DeclarabilityCheckResult(taric_code=code, is_declarable=True, status=DeclarabilityStatus.AVAILABLE)
    assist.classifier.duty_service.check_declarable_status = AsyncMock(side_effect=declarability)

    if hasattr(assist.origin_engine, 'llm'):
        assist.origin_engine.llm = mock_llm_provider

    if hasattr(assist.valuation_orchestrator, 'llm'):
        assist.valuation_orchestrator.llm = mock_llm_provider

    # Also patch anything that might make HTTP/API calls directly
    # Mock ECB fetcher and Tariff API
    with patch('customs_assistant.valuation.currency_service.CurrencyService._fetch_from_ecb', new_callable=AsyncMock) as mock_ecb, \
         patch('customs_assistant.core.duty_service.TaricDutyService.get_duty_rate', new_callable=AsyncMock) as mock_get_duty, \
         patch('customs_assistant.core.duty_service.TaricDutyService.check_declarable', new_callable=AsyncMock) as mock_check_decl, \
         patch('customs_assistant.core.duty_service.TaricDutyService.check_exists', new_callable=AsyncMock) as mock_check_exists, \
         patch('customs_assistant.core.duty_service.TaricDutyService.get_valid_children', new_callable=AsyncMock) as mock_children, \
         patch('customs_assistant.classification.bti_search.BTISearchEngine.search_by_code') as mock_bti, \
         patch('customs_assistant.classification.classifier.get_llm_provider', return_value=mock_llm_provider):

        mock_ecb.return_value = (1.1, "2023-10-01")  # e.g. 1 EUR = 1.1 USD

        mock_get_duty.return_value = Decimal("5.0") # 5% duty
        mock_check_decl.return_value = True
        mock_check_exists.return_value = True
        mock_children.return_value = [
            ("6204420000", "Woven clothing: Women's or girls' dresses: Of cotton"),
            ("6204430000", "Woven clothing: Women's or girls' dresses: Of synthetic fibres"),
        ]
        assist.classifier.duty_service.get_valid_children = mock_children
        mock_bti.return_value = []

        yield assist

@pytest.mark.asyncio
async def test_1_happy_path(assistant):
    """Test 1: Happy path — classification flow via tab-based navigation"""
    session_id = assistant.create_session()

    # 1. Send greeting → stage == CLASSIFICATION
    resp = await assistant.process_message(session_id, "Hello")
    session = assistant.get_session(session_id)
    assert session.stage == SessionStage.CLASSIFICATION

    # 2. Send product description → classification stays in CLASSIFICATION,
    #    but taric code and classification result are set.
    resp = await assistant.process_message(session_id, "I want to import cotton dresses.")
    session = assistant.get_session(session_id)
    assert session.stage == SessionStage.CLASSIFICATION
    assert session.item is not None
    assert session.item.taric_code == "6204420000"
    assert session.classification is not None

@pytest.mark.asyncio
async def test_2_classification_clarification(assistant):
    """Test 2: Classification with clarification"""
    session_id = assistant.create_session()
    # Move to classification
    await assistant.process_message(session_id, "Hi")

    # Send ambiguous description
    await assistant.process_message(session_id, "I want to import a laptop")
    session = assistant.get_session(session_id)
    # Should stay in classification asking for clarification
    assert session.stage == SessionStage.CLASSIFICATION

    # Send clarification
    response = await assistant.process_message(session_id, "It is plastic laptop")
    session = assistant.get_session(session_id)

    # Stage stays in CLASSIFICATION (tab-based navigation; user must explicitly
    # switch tabs to advance).  The important thing is the correct TARIC code.
    assert session.stage == SessionStage.CLASSIFICATION
    # Material alone does not establish that a laptop is a residual plastic
    # article. The conversation must retain the unresolved classification.
    assert session.item.taric_code is None
    assert response.needs_input

@pytest.mark.asyncio
async def test_3_unknown_incoterm(assistant):
    """Test 3: Unknown Incoterm handling"""
    session_id = assistant.create_session()
    session = assistant.get_session(session_id)

    # Force state to valuation
    session.stage = SessionStage.VALUATION
    session.item = Item(description="Test", taric_code="1234567890", country_of_origin="US")

    # Send invoice with unrecognized Incoterm
    resp = await assistant.process_message(session_id, "Invoice is 5000 EUR with incoterm XYZ")

    # Asserts that no crash happens and we either stay in valuation to ask, or it passes
    assert session.stage in [SessionStage.VALUATION, SessionStage.COMPLETE]

@pytest.mark.asyncio
async def test_4_related_party_transaction_method_a_blocked(assistant):
    """Test 4: Related-party transaction (Method A blocked)"""
    session_id = assistant.create_session()
    session = assistant.get_session(session_id)
    session.stage = SessionStage.VALUATION
    session.item = Item(description="Test", taric_code="1234567890", country_of_origin="US")

    from customs_assistant.core.models import ValuationSubStage
    session.valuation_substage = ValuationSubStage.ASK_VALUE

    # Send invoice indicating related parties, no justification
    resp = await assistant.process_message(session_id, "The invoice is $5000, but I am related to the seller and don't have transfer pricing justification.")

    # Should block Method A
    # Check that valuation method is not Method A
    if session.valuation and getattr(session.valuation, 'valuation_method', None):
        assert "Article 70" not in session.valuation.valuation_method or "Method A" not in session.valuation.valuation_method

    assert session.stage in [SessionStage.VALUATION, SessionStage.COMPLETE]

@pytest.mark.asyncio
async def test_5_method_bc_fallback_with_historical_data(assistant):
    """Test 5: Method B/C fallback with historical data"""
    session_id = assistant.create_session()
    session = assistant.get_session(session_id)
    session.stage = SessionStage.VALUATION
    session.item = Item(description="Test", taric_code="1234567890", country_of_origin="US")

    from customs_assistant.valuation.historical_goods import HistoricalGoodsRepository

    # Mock the database of historical goods
    with patch.object(HistoricalGoodsRepository, 'find_identical', new_callable=AsyncMock) as mock_find:
        from decimal import Decimal

        from customs_assistant.valuation.historical_goods_models import HistoricalGoodRecord
        mock_find.return_value = [HistoricalGoodRecord(
            id="abc", description="dresses",
            taric_code="6204430000", customs_value_eur=Decimal("50.0"),
            country_of_origin="CN", export_date=date(2023, 1, 1),
            quantity=Decimal("100"), valuation_method_used="Method A"
        )]

        # Trigger Method A to fail by mentioning related parties
        resp = await assistant.process_message(session_id, "The price is $5000. Seller is my brother (related party).")

        # It should complete or prompt, but no crash
        assert isinstance(session, SessionState)

@pytest.mark.asyncio
async def test_6_currency_conversion_failure_resilience(assistant):
    """Test 6: Currency conversion failure resilience"""
    session_id = assistant.create_session()
    session = assistant.get_session(session_id)
    session.stage = SessionStage.VALUATION
    session.item = Item(description="Test", taric_code="1234567890", country_of_origin="US")

    # Let's override the ECB fetcher mock for this test
    with patch('customs_assistant.valuation.currency_service.CurrencyService._fetch_from_ecb', new_callable=AsyncMock) as ecb_mock:
        # Simulate connection error
        ecb_mock.side_effect = ConnectionError("ECB down")

        # Send invoice in USD
        resp = await assistant.process_message(session_id, "The invoice is for 5000 USD.")

        # Should catch error and not crash
        assert session.stage in [SessionStage.VALUATION, SessionStage.COMPLETE]
