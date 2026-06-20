"""SPR-074 classification conflict handling tests."""

from __future__ import annotations

import pytest

from customs_assistant.batch.declaration_classification import classify_declaration_line
from tests.reproductions.repro_spr_074_classification_conflict_handling import (
    FakeClassifier,
    _hdpe_line_with_finished_pipe_dimensions,
    _hdpe_line_with_temporary_storage_typo,
    _hdpe_result,
    _line_with_competing_source_codes,
)


@pytest.mark.asyncio
async def test_support_document_description_typo_is_non_blocking_warning() -> None:
    """Temporary storage typo does not become classification conflict."""

    workbench = await classify_declaration_line(
        _hdpe_line_with_temporary_storage_typo(),
        classifier=FakeClassifier(_hdpe_result()),
    )
    actions = {action.action_id: action for action in workbench.review_actions}

    assert workbench.candidates[0].taric_code == "3901209000"
    assert "classification_evidence_conflict" not in actions
    assert actions["source_document_description_typo"].blocking is False


@pytest.mark.asyncio
async def test_finished_pipe_dimensions_create_product_form_conflict() -> None:
    """Finished article evidence remains a blocking product-form conflict."""

    workbench = await classify_declaration_line(
        _hdpe_line_with_finished_pipe_dimensions(),
        classifier=FakeClassifier(_hdpe_result()),
    )

    assert any(
        action.action_id == "physical_form_conflict" and action.blocking
        for action in workbench.review_actions
    )


@pytest.mark.asyncio
async def test_competing_source_hs_codes_block_classification() -> None:
    """Competing document codes are separated from description typo warnings."""

    workbench = await classify_declaration_line(
        _line_with_competing_source_codes(),
        classifier=FakeClassifier(_hdpe_result()),
    )

    assert any(
        action.action_id == "competing_tariff_code_conflict" and action.blocking
        for action in workbench.review_actions
    )
    assert (
        sum(
            1
            for action in workbench.review_actions
            if action.action_id == "competing_tariff_code_conflict"
        )
        == 1
    )


@pytest.mark.asyncio
async def test_high_confidence_deterministic_review_is_not_conflict() -> None:
    """Reviewer workflow verification is separate from conflict labels."""

    line = _hdpe_line_with_temporary_storage_typo()
    workbench = await classify_declaration_line(
        line.model_copy(
            update={
                "classification_evidence": line.classification_evidence.model_copy(
                    update={"contradictions": []},
                    deep=True,
                )
            },
            deep=True,
        ),
        classifier=FakeClassifier(_hdpe_result()),
    )
    actions = {action.action_id for action in workbench.review_actions}

    assert "reviewer_decision_required" in actions
    assert "classification_evidence_conflict" not in actions
