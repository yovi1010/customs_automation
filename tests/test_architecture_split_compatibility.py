"""Smoke tests for behavior-preserving architecture split surfaces."""

from __future__ import annotations

import logging

from app.factory import create_app
from app.routes import RouteGroup, registered_route_groups
from customs_assistant.core.model_domains.classification import ClassificationResult
from customs_assistant.core.model_domains.origin import OriginFlowResult
from customs_assistant.core.model_domains.session import SessionState
from customs_assistant.core.model_domains.valuation import ValuationResult
from customs_assistant.core.models import (
    ClassificationResult as CoreClassificationResult,
)
from customs_assistant.core.models import (
    OriginFlowResult as CoreOriginFlowResult,
)
from customs_assistant.core.models import (
    SessionState as CoreSessionState,
)
from customs_assistant.core.models import (
    ValuationResult as CoreValuationResult,
)
from customs_assistant.origin.import_flow import import_flow_step
from customs_assistant.origin.llm_query import parse_origin_llm_response


def test_domain_model_modules_preserve_core_import_compatibility() -> None:
    """Domain model modules re-export the existing public core models."""

    assert ClassificationResult is CoreClassificationResult
    assert OriginFlowResult is CoreOriginFlowResult
    assert ValuationResult is CoreValuationResult
    assert SessionState is CoreSessionState


def test_app_factory_and_route_registry_are_importable() -> None:
    """App factory and route groups expose app-main decomposition points."""

    assert callable(create_app)
    assert RouteGroup.BATCH in registered_route_groups()
    assert RouteGroup.CHAT in registered_route_groups()


def test_origin_llm_parser_and_import_flow_module_are_behavior_preserving() -> None:
    """Origin query parsing and deterministic import step helpers are available."""

    parsed = parse_origin_llm_response(
        '```json\n{"status": "requires_more_info", "missing_information": []}\n```',
        logger=logging.getLogger(__name__),
    )
    result = OriginFlowResult(
        status="requires_more_info",
        trade_direction="import",
        next_field="partner_country",
    )

    assert parsed["status"] == "requires_more_info"
    assert import_flow_step(result) == "ask_partner_country"


def test_batch_flow_step_modules_import_current_public_components() -> None:
    """Batch flow-step modules provide step-scoped imports."""

    from app.pages.batch.flow_steps import classify, export, origin, triage, upload, valuation

    assert callable(upload.FileQueueList)
    assert callable(triage.OcrVerificationPanel)
    assert callable(classify.ProgressiveReviewTable)
    assert callable(origin.BatchOriginControls)
    assert callable(valuation.RegulatoryReviewPanel)
    assert callable(export.render_batch_page)
