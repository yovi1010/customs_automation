"""SET_1 classification decision regression tests."""

from __future__ import annotations

import pytest

from customs_assistant.batch.declaration_classification import (
    DeclarationClassificationCandidateSource,
    DocumentCodeCandidateExpansion,
    TaricDocumentCodeExpansionProvider,
    approve_declaration_classification,
    classify_declaration_line,
)

from .batch_set1_helpers import (
    FakeClassifier,
    assert_mentions_physical_rejection,
    fixture_alternative_for_pipe,
    hostalen_classification_result,
    hostalen_line_with_classification_evidence,
)


class FakeExpansionProvider:
    """Fake document-code expansion provider used to avoid live TARIC calls."""

    def __init__(self) -> None:
        self.codes: list[str] = []

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Expand only SET_1's 8-digit CN code."""

        self.codes.append(code)
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Polymers of ethylene, specific gravity >= 0.94",
                source_document="Bill_of_Landing.pdf",
                confidence=0.9,
            )
        ]


class FailingExpansionProvider:
    """Document-code expansion fake that simulates a TARIC service failure."""

    def __init__(self) -> None:
        self.codes: list[str] = []

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Raise after recording the requested document CN code."""

        _ = language
        self.codes.append(code)
        raise OSError("TARIC expansion unavailable")


class RecordingDutyService:
    """Duty service fake that records whether live declarability was requested."""

    def __init__(self) -> None:
        self.validate_declarability: list[bool] = []

    async def get_valid_children(
        self,
        prefix: str,
        max_results: int = 10,
        language: str | None = None,
        include_ancestor_descriptions: bool = False,
        validate_declarability: bool = False,
    ) -> list[tuple[str, str]]:
        """Return no cache children while recording the live-validation flag."""

        _ = max_results, language, include_ancestor_descriptions
        assert prefix == "39012090"
        self.validate_declarability.append(validate_declarability)
        return []


@pytest.mark.asyncio
async def test_set1_classification_context_includes_decisive_evidence() -> None:
    """BATCH sends density, packaging, document HS, and no-article evidence to classification."""

    fake_classifier = FakeClassifier(hostalen_classification_result())
    workbench = await classify_declaration_line(
        hostalen_line_with_classification_evidence(),
        classifier=fake_classifier,
        document_code_expansion_provider=FakeExpansionProvider(),
    )

    assert fake_classifier.items
    context = fake_classifier.items[0].additional_context
    assert context is not None
    assert "density 0.959 g/cm3" in context
    assert "935 bags" in context
    assert "17 pallets" in context
    assert "39012090" in context
    assert "Finished-article indicators: none evidenced" in context

    selected = next(candidate for candidate in workbench.candidates if candidate.selected)
    assert selected.taric_code == "3901209000"
    assert selected.source == DeclarationClassificationCandidateSource.DETERMINISTIC_RULE


@pytest.mark.asyncio
async def test_taric_document_code_expansion_defaults_to_local_conventional_candidate() -> None:
    """Default document-code expansion must not require live TARIC declarability."""

    duty_service = RecordingDutyService()
    provider = TaricDocumentCodeExpansionProvider(duty_service=duty_service)

    expansions = await provider.expand("39012090")

    assert duty_service.validate_declarability == [False]
    assert [expansion.taric_code for expansion in expansions] == ["3901209000"]
    assert expansions[0].source_code == "39012090"


@pytest.mark.asyncio
async def test_set1_workbench_selects_hdpe_primary_form_and_rejects_pipe_candidate() -> None:
    """SET_1 selects 3901209000 and keeps 3917211010 as an explicit rejection."""

    workbench = await classify_declaration_line(
        hostalen_line_with_classification_evidence(),
        classifier=FakeClassifier(hostalen_classification_result()),
        document_code_expansion_provider=FakeExpansionProvider(),
    )

    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert "3901209000" in candidates
    assert "3917211010" in candidates
    assert candidates["3901209000"].selected is True
    assert candidates["3917211010"].selected is False
    assert_mentions_physical_rejection(candidates["3917211010"].reasoning)

    approved = approve_declaration_classification(
        workbench,
        selected_taric_code="3901209000",
        reviewer="broker-regression",
        notes="SET_1 golden outcome.",
    )
    assert approved.can_advance_to_taric_enrichment is True


@pytest.mark.asyncio
async def test_set1_wrong_pipe_selection_is_blocked_by_document_code_and_physical_evidence() -> None:
    """A model-selected 3917 result cannot advance when source HS and packing support 3901."""

    pipe_reason = fixture_alternative_for_pipe().reason
    result = hostalen_classification_result(selected_code="3917211010")
    result = result.model_copy(
        update={
            "description": "Tubes, pipes and hoses, rigid, of polymers of ethylene",
            "reasoning": (
                "Model treated HDPE PIPE wording as a finished pipe article without "
                "resolving packing, density, or document HS evidence."
            ),
            "alternatives": [
                result.alternatives[0].model_copy(
                    update={
                        "code": "3901209000",
                        "description": "Polymers of ethylene, specific gravity >= 0.94",
                        "reason_rejected": "Model did not use the document-supplied code.",
                    }
                )
            ],
        },
        deep=True,
    )
    workbench = await classify_declaration_line(
        hostalen_line_with_classification_evidence(),
        classifier=FakeClassifier(result),
        document_code_expansion_provider=FakeExpansionProvider(),
    )

    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert candidates["3917211010"].selected is True
    assert "3901209000" in candidates
    assert candidates["39012090"].source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED
    assert candidates["3901209000"].source is (
        DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED
    )
    assert any(
        action.action_id == "source_code_mismatch" and action.blocking
        for action in workbench.review_actions
    )
    assert workbench.can_advance_to_taric_enrichment is False
    approved = approve_declaration_classification(
        workbench,
        selected_taric_code="3917211010",
        reviewer="broker-regression",
        notes="Unsafe SET_1 pipe approval attempt.",
    )
    assert any(
        action.action_id == "source_code_mismatch" and action.blocking
        for action in approved.review_actions
    )
    assert approved.can_advance_to_taric_enrichment is False
    assert_mentions_physical_rejection(pipe_reason)


@pytest.mark.asyncio
async def test_set1_document_supplied_cn_is_available_before_final_approval() -> None:
    """The 8-digit document CN 39012090 expands to a 10-digit candidate before approval."""

    provider = FakeExpansionProvider()
    workbench = await classify_declaration_line(
        hostalen_line_with_classification_evidence(),
        classifier=FakeClassifier(hostalen_classification_result(selected_code="3917211010")),
        document_code_expansion_provider=provider,
    )

    candidate = next(candidate for candidate in workbench.candidates if candidate.taric_code == "3901209000")
    assert provider.codes == ["39012090"]
    source_candidate = next(candidate for candidate in workbench.candidates if candidate.taric_code == "39012090")
    assert source_candidate.source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED
    assert candidate.source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED_EXPANDED


@pytest.mark.asyncio
async def test_generic_placeholder_with_failed_expansion_requires_declarable_taric_review() -> None:
    """A generic same-HS placeholder must not silently win when document CN expansion fails."""

    result = hostalen_classification_result().model_copy(
        update={
            "taric_code": "3901200000",
            "taric_code_formatted": "3901.20.00.00",
            "description": "Polymers of ethylene, specific gravity >= 0.94",
            "selection_decision_source": "chapter39_primary_form_guardrail",
        },
        deep=True,
    )
    provider = FailingExpansionProvider()

    workbench = await classify_declaration_line(
        hostalen_line_with_classification_evidence(),
        classifier=FakeClassifier(result),
        document_code_expansion_provider=provider,
    )

    candidates = {candidate.taric_code: candidate for candidate in workbench.candidates}
    assert provider.codes == ["39012090"]
    assert "39012090" in candidates
    assert "3901209000" not in candidates
    assert candidates["39012090"].source is DeclarationClassificationCandidateSource.DOCUMENT_SUPPLIED
    assert candidates["39012090"].selected is True
    assert candidates["3901200000"].selected is False
    action = next(action for action in workbench.review_actions if action.action_id == "declarable_taric_required")
    assert action.blocking is True
    assert workbench.can_advance_to_taric_enrichment is False
