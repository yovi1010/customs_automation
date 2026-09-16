"""BTI/ECJ retrieval failures must surface as not-checked review reasons."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidate,
    DeclarationClassificationCandidateSource,
    DeclarationClassificationDecision,
    DeclarationClassificationDecisionStatus,
    _review_actions,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.models import ClassificationResult, ClassificationWarning, ConfidenceLevel, Item

pytestmark = pytest.mark.asyncio


def _result_with_warning() -> ClassificationResult:
    return ClassificationResult(
        taric_code="3901209000",
        taric_code_formatted="3901.20.90.00",
        description="Polyethylene",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="Synthetic classification.",
        legal_notes_used=[],
        classification_warnings=[
            ClassificationWarning(
                warning_type="precedent_evidence_not_checked",
                severity="review_required",
                message="Precedent retrieval failed for bti, ecj; BTI/ECJ evidence was not checked.",
            )
        ],
    )


async def test_retrieval_failures_return_not_checked_sources() -> None:
    classifier = TARICClassifier(llm_provider=MagicMock())
    bti_search = MagicMock()
    bti_search.search_by_product_candidates_async = None
    bti_search.search_by_product_candidates = None
    bti_search.search_by_product.side_effect = RuntimeError("bti down")
    bti_search.vector_diagnostics = []
    classifier.bti_search = bti_search
    classifier.ecj_search.search_pre_classification = AsyncMock(side_effect=RuntimeError("ecj down"))
    classifier.context_engine.identify_likely_chapters = MagicMock(return_value=["39"])

    response = await classifier._retrieve_pre_classification_evidence(
        Item(description="plastic granules", country_of_origin="TR"),
        "chapter 39 plastics",
    )
    evidence, _query_hash, _corpus, diagnostics, failed_sources = response

    assert evidence == []
    assert failed_sources == ["bti", "ecj"]
    assert any(item.get("status") == "not_checked" for item in diagnostics if isinstance(item, dict))
    block = classifier._format_pre_classification_evidence_block(
        evidence,
        retrieval_failures=failed_sources,
    )
    assert "not checked" in block
    assert "none exists" in block

    result = ClassificationResult(
        taric_code="3901209000",
        taric_code_formatted="3901.20.90.00",
        description="Polyethylene",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="Synthetic classification.",
        legal_notes_used=[],
    )
    classifier._apply_precedent_not_checked_warnings(result, failed_sources)
    assert result.requires_final_confirmation is True
    assert any(
        warning.warning_type == "precedent_evidence_not_checked"
        for warning in result.classification_warnings
    )


async def test_workbench_maps_not_checked_precedent_to_review_action() -> None:
    result = _result_with_warning()
    line = NormalizedDeclarationLine(
        line_id="line-1",
        source_line_id="src-1",
        description="plastic granules",
        hs_code="3901209000",
    )
    decision = DeclarationClassificationDecision(
        status=DeclarationClassificationDecisionStatus.PENDING,
        selected_taric_code="3901209000",
    )
    actions = _review_actions(
        line,
        result,
        [
            DeclarationClassificationCandidate(
                rank=1,
                taric_code="3901209000",
                description="Polyethylene",
                source=DeclarationClassificationCandidateSource.MODEL_PRIMARY,
                selected=True,
            )
        ],
        decision,
    )
    assert any(action.action_id == "classification_warning_precedent_evidence_not_checked" for action in actions)
    assert any(action.blocking for action in actions if "precedent_evidence_not_checked" in action.action_id)
