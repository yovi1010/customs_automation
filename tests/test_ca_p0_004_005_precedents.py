"""Tests for CA-P0-004 and CA-P0-005 classification precedent handling."""

from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fasthtml.core import to_xml

from app.i18n import get_lang, set_lang
from app.pages.chat.fasthtml_routes import ClassificationState
from customs_assistant.classification import classifier as classifier_module
from customs_assistant.classification.candidate_workbench import build_candidate_workbench
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.models import (
    BTIDecision,
    ClassificationResult,
    ClassificationWarning,
    ConfidenceLevel,
    ECJRuling,
    Item,
    PreClassificationEvidence,
)



@pytest.fixture(autouse=True)
def isolate_precedent_policy_from_candidate_comparison(monkeypatch):
    """Test precedent policy; official comparison has its own contract suite."""
    async def retain_provisional_result(item, result, **kwargs):
        return result

    monkeypatch.setattr(
        "customs_assistant.classification.evidence_comparison.compare_candidates",
        retain_provisional_result,
    )
    async def validated_candidate(self, item, result):
        return result

    monkeypatch.setattr(TARICClassifier, "_apply_deterministic_candidate_pipeline", validated_candidate)

def _bti(reference: str, code: str, description: str) -> BTIDecision:
    return BTIDecision(
        bti_reference=reference,
        issuing_country="DE",
        nomenclature_code=code,
        description_of_goods=description,
        classification_justification=f"Classified under {code}.",
        keywords=description,
        start_date="2026-01-01",
        status="VALID",
        holder_match=False,
        date_of_issue="2026-01-10",
    )


def _llm_response(code: str = "9503007001") -> str:
    return f"""
{{
    "taric_code": "{code}",
    "description": "Final precedent-backed code",
    "confidence": "high",
    "confidence_reasoning": "Accepted stronger BTI evidence after comparing alternatives.",
    "reasoning": "Accepted precedent DE-B and rejected precedent DE-A as distinguishable by intended use.",
    "alternatives": [
        {{"code": "3926909790", "description": "Plastic articles", "reason_rejected": "Rejected precedent DE-A because toy use predominates."}}
    ],
    "legal_notes_used": ["Chapter 95 Note 1"],
    "needs_clarification": false
}}
"""


@pytest.mark.asyncio
async def test_pre_classification_bti_candidates_are_injected_before_llm() -> None:
    """Conflicting BTI candidates are present in the prompt before generation."""

    events: list[str] = []
    llm = MagicMock()
    llm.generate = AsyncMock(side_effect=lambda **_: events.append("llm") or _llm_response())

    bti_engine = MagicMock()
    bti_engine.search_by_product.side_effect = (
        lambda *_, **__: events.append("bti") or [
            _bti("DE-A", "3926909790", "plastic collectible figure"),
            _bti("DE-B", "9503007001", "toy figure for children"),
        ]
    )
    bti_engine.search_by_code.return_value = []
    bti_engine.corpus_version.return_value = "bti-fixture-v1"

    ecj_engine = MagicMock()
    ecj_engine.embedding_not_checked = False
    ecj_engine.search_pre_classification = AsyncMock(
        side_effect=lambda **_: events.append("ecj") or []
    )
    ecj_engine.search = AsyncMock(return_value=[])
    ecj_engine.corpus_version.return_value = "ecj-fixture-v1"

    with (
        patch("customs_assistant.classification.classifier.BTISearchEngine", return_value=bti_engine),
        patch("customs_assistant.classification.classifier.ECJSearchEngine", return_value=ecj_engine),
        patch("customs_assistant.classification.classifier.TaricDutyService") as duty_service_cls,
    ):
        duty_service_cls.return_value.check_declarable = AsyncMock(return_value=True)
        classifier = TARICClassifier(llm_provider=llm)
        classifier.context_engine.get_classification_context = AsyncMock(
            return_value="## Chapter 39\n## Chapter 95"
        )

        result = await classifier.classify(
            Item(
                description="painted plastic toy figure",
                material="plastic",
                intended_use="children's toy",
            )
        )

    prompt = llm.generate.call_args.kwargs["prompt"]
    assert events[:3] == ["bti", "ecj", "llm"]
    assert "## Pre-classification evidence" in prompt
    assert "Candidate code: 3926909790" in prompt
    assert "Candidate code: 9503007001" in prompt
    assert "post-decision" not in prompt.lower()
    assert "Accepted precedent DE-B" in result.reasoning
    assert "rejected precedent DE-A" in result.reasoning
    assert len(result.pre_classification_evidence) == 2


@pytest.mark.asyncio
async def test_ecj_candidates_are_available_before_llm_call() -> None:
    """ECJ candidates retrieved from BTI headings are injected into the prompt."""

    llm = MagicMock()
    llm.generate = AsyncMock(return_value=_llm_response("3926909790"))
    bti_engine = MagicMock()
    bti_engine.search_by_product.return_value = [
        _bti("DE-A", "3926909790", "plastic component")
    ]
    bti_engine.search_by_code.return_value = []
    bti_engine.corpus_version.return_value = "bti-fixture-v1"
    ecj_engine = MagicMock()
    ecj_engine.embedding_not_checked = False
    ecj_engine.search_pre_classification = AsyncMock(
        return_value=[
            ECJRuling(
                case_number="C-111/24",
                title="Plastic article classification",
                date="2025-01-15",
                taric_codes_discussed=["3926"],
                summary="Objective characteristics decide heading 3926.",
                relevance="Supports heading 3926 for similar plastic articles.",
            )
        ]
    )
    ecj_engine.search = AsyncMock(return_value=[])
    ecj_engine.corpus_version.return_value = "ecj-fixture-v1"

    with (
        patch("customs_assistant.classification.classifier.BTISearchEngine", return_value=bti_engine),
        patch("customs_assistant.classification.classifier.ECJSearchEngine", return_value=ecj_engine),
        patch("customs_assistant.classification.classifier.TaricDutyService") as duty_service_cls,
    ):
        duty_service_cls.return_value.check_declarable = AsyncMock(return_value=True)
        classifier = TARICClassifier(llm_provider=llm)
        classifier.context_engine.get_classification_context = AsyncMock(return_value="## Chapter 39")

        result = await classifier.classify(Item(description="moulded plastic article"))

    prompt = llm.generate.call_args.kwargs["prompt"]
    ecj_engine.search_pre_classification.assert_awaited_once()
    assert "C-111/24" in prompt
    assert any(evidence.source_type == "ecj" for evidence in result.pre_classification_evidence)


@pytest.mark.asyncio
async def test_conflicting_persuasive_btis_create_review_warning_and_downgrade() -> None:
    """Conflicting pre-classification BTIs prevent silent high-confidence reliance."""

    llm = MagicMock()
    llm.generate = AsyncMock(return_value=_llm_response("3926909790"))
    bti_engine = MagicMock()
    bti_engine.search_by_product.return_value = [
        _bti("DE-A", "3926909790", "plastic toy-like article"),
        _bti("FR-B", "3926909791", "plastic toy-like article with a different TARIC split"),
    ]
    bti_engine.search_by_code.return_value = []
    bti_engine.corpus_version.return_value = "bti-fixture-v2"
    ecj_engine = MagicMock()
    ecj_engine.embedding_not_checked = False
    ecj_engine.search_pre_classification = AsyncMock(return_value=[])
    ecj_engine.search = AsyncMock(return_value=[])
    ecj_engine.corpus_version.return_value = "ecj-fixture-v1"

    with (
        patch("customs_assistant.classification.classifier.BTISearchEngine", return_value=bti_engine),
        patch("customs_assistant.classification.classifier.ECJSearchEngine", return_value=ecj_engine),
        patch("customs_assistant.classification.classifier.TaricDutyService") as duty_service_cls,
    ):
        duty_service_cls.return_value.check_declarable = AsyncMock(return_value=True)
        classifier = TARICClassifier(llm_provider=llm)
        classifier.context_engine.get_classification_context = AsyncMock(return_value="## Chapter 39")

        result = await classifier.classify(Item(description="plastic toy-like article"))

    assert result.confidence == ConfidenceLevel.MEDIUM
    assert result.requires_final_confirmation
    assert result.classification_warnings[0].warning_type == "conflicting_bti"
    assert "3926909790" in result.classification_warnings[0].affected_codes
    assert "3926909791" in result.classification_warnings[0].affected_codes


def test_unrelated_bti_candidate_codes_do_not_create_conflict_warning() -> None:
    """Different-code BTIs outside the selected CN code should not downgrade chat results."""

    classifier = TARICClassifier(llm_provider=MagicMock())
    result = ClassificationResult(
        taric_code="8507600090",
        taric_code_formatted="8507.60.00.90",
        description="Lithium-ion accumulators",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Heading 8507 covers lithium-ion accumulators.",
        pre_classification_evidence=[
            PreClassificationEvidence(
                candidate_code="8507600090",
                source_type="bti",
                source_reference="BATTERY-BTI",
                product_similarity_summary="Matched product terms: lithium, battery.",
                product_overlap_terms=["lithium", "battery"],
                product_overlap_score=0.8,
                legal_status="persuasive_only",
                reason_may_apply="Similar lithium battery goods.",
                reason_may_not_apply="Third-party BTI.",
                match_quality="strong",
                bti_decision=_bti("BATTERY-BTI", "8507600090", "Lithium-ion battery pack"),
            ),
            PreClassificationEvidence(
                candidate_code="85444290",
                source_type="bti",
                source_reference="CABLE-BTI",
                product_similarity_summary="Matched product terms: lithium, battery.",
                product_overlap_terms=["lithium", "battery"],
                product_overlap_score=0.8,
                legal_status="persuasive_only",
                reason_may_apply="Shares battery terms.",
                reason_may_not_apply="Cable assembly, not an accumulator.",
                match_quality="strong",
                bti_decision=_bti("CABLE-BTI", "85444290", "Cable with battery connector"),
            ),
        ],
    )

    classifier._apply_precedent_conflict_warnings(result, language="en")

    assert result.confidence == ConfidenceLevel.HIGH
    assert not result.requires_final_confirmation
    assert result.classification_warnings == []


@pytest.mark.asyncio
async def test_weak_and_distinguishable_btis_do_not_create_conflict_warning() -> None:
    """Noisy adjective matches and marker-part precedents should not downgrade markers."""

    llm = MagicMock()
    llm.generate = AsyncMock(
        return_value=_llm_response("9608200000").replace(
            '"Final precedent-backed code"',
            '"Felt-tipped and other porous-tipped pens and markers"',
        )
    )
    bti_engine = MagicMock()
    bti_engine.search_by_product.return_value = [
        _bti("DE-MARKER", "9608200000********0***", "permanent marker with porous tip"),
        _bti("PL-MARKER", "96082000**************", "permanent markers"),
        _bti("CZ-TIPS", "9608910020************", "tips for markers"),
        _bti("FR-MAGNET", "8505111028************", "permanent magnet"),
    ]
    bti_engine.search_by_code.return_value = [
        _bti("DE-MARKER", "9608200000********0***", "permanent marker with porous tip")
    ]
    bti_engine.corpus_version.return_value = "bti-fixture-v-noise"
    ecj_engine = MagicMock()
    ecj_engine.embedding_not_checked = False
    ecj_engine.search_pre_classification = AsyncMock(return_value=[])
    ecj_engine.search = AsyncMock(return_value=[])
    ecj_engine.corpus_version.return_value = "ecj-fixture-v1"

    with (
        patch("customs_assistant.classification.classifier.BTISearchEngine", return_value=bti_engine),
        patch("customs_assistant.classification.classifier.ECJSearchEngine", return_value=ecj_engine),
        patch("customs_assistant.classification.classifier.TaricDutyService") as duty_service_cls,
    ):
        duty_service_cls.return_value.check_declarable = AsyncMock(return_value=True)
        duty_service_cls.return_value.get_valid_children = AsyncMock(return_value=[])
        classifier = TARICClassifier(llm_provider=llm)
        classifier.context_engine.get_classification_context = AsyncMock(return_value="## Chapter 96")

        result = await classifier.classify(Item(description="permanent markers"))

    assert result.confidence == ConfidenceLevel.HIGH
    assert not any(warning.warning_type == "conflicting_bti" for warning in result.classification_warnings)
    assert {evidence.normalized_candidate_code for evidence in result.pre_classification_evidence} == {
        "9608200000",
        "96082000",
        "9608910020",
        "8505111028",
    }
    magnet = next(evidence for evidence in result.pre_classification_evidence if evidence.source_reference == "FR-MAGNET")
    assert magnet.match_quality == "weak"


@pytest.mark.asyncio
async def test_llm_ignoring_stronger_bti_evidence_requires_human_review() -> None:
    """A final code outside the strongest BTI-backed candidate cannot pass silently."""

    llm = MagicMock()
    llm.generate = AsyncMock(return_value=_llm_response("3926909790"))
    bti_engine = MagicMock()
    bti_engine.search_by_product.return_value = [
        _bti("DE-B", "9503007001", "plastic toy figure for children")
    ]
    bti_engine.search_by_code.return_value = []
    bti_engine.corpus_version.return_value = "bti-fixture-v3"
    ecj_engine = MagicMock()
    ecj_engine.embedding_not_checked = False
    ecj_engine.search_pre_classification = AsyncMock(return_value=[])
    ecj_engine.search = AsyncMock(return_value=[])
    ecj_engine.corpus_version.return_value = "ecj-fixture-v1"

    with (
        patch("customs_assistant.classification.classifier.BTISearchEngine", return_value=bti_engine),
        patch("customs_assistant.classification.classifier.ECJSearchEngine", return_value=ecj_engine),
        patch("customs_assistant.classification.classifier.TaricDutyService") as duty_service_cls,
    ):
        duty_service_cls.return_value.check_declarable = AsyncMock(return_value=True)
        classifier = TARICClassifier(llm_provider=llm)
        classifier.context_engine.get_classification_context = AsyncMock(return_value="## Chapter 95")

        result = await classifier.classify(Item(description="plastic toy figure"))

    assert result.taric_code == "3926909790"
    assert result.requires_final_confirmation
    assert result.classification_warnings[0].warning_type == "precedent_mismatch"
    assert result.classification_warnings[0].affected_codes == ["3926909790", "9503007001"]
    assert "9503007001" not in result.classification_warnings[0].message
    assert result.confidence == ConfidenceLevel.MEDIUM


def test_unrelated_pre_classification_bti_does_not_create_selection_warning() -> None:
    """A weakly related pre-classification BTI from another heading must not confuse users."""

    classifier = TARICClassifier(llm_provider=MagicMock())
    result = ClassificationResult(
        taric_code="8703239000",
        taric_code_formatted="8703.23.90.00",
        description="Used passenger motor cars exceeding 1500 cm3 but not exceeding 3000 cm3",
        confidence=ConfidenceLevel.HIGH,
        reasoning="Heading 8703 covers passenger cars.",
        pre_classification_evidence=[
            PreClassificationEvidence(
                candidate_code="8508110000",
                normalized_candidate_code="8508110000",
                source_type="bti",
                source_reference="DEBTI44666/25-1",
                product_similarity_summary="Matched product terms: 1550.",
                product_overlap_terms=["1550"],
                product_overlap_score=1.0,
                legal_status="persuasive_only",
                reason_may_apply="Retrieved by broad product search.",
                reason_may_not_apply="Different product heading and no shared goods identity.",
                matched_terms=["1550"],
                match_quality="strong",
                bti_decision=_bti("DEBTI44666/25-1", "8508110000", "Vacuum cleaner"),
            ),
            PreClassificationEvidence(
                candidate_code="8508110000",
                normalized_candidate_code="8508110000",
                source_type="bti",
                source_reference="DEBTI41764/25-1",
                product_similarity_summary="Matched product terms: 1550.",
                product_overlap_terms=["1550"],
                product_overlap_score=1.0,
                legal_status="persuasive_only",
                reason_may_apply="Retrieved by broad product search.",
                reason_may_not_apply="Different product heading and no shared goods identity.",
                matched_terms=["1550"],
                match_quality="strong",
                bti_decision=_bti("DEBTI41764/25-1", "8508110000", "Vacuum cleaner"),
            ),
        ],
    )

    classifier._apply_precedent_selection_warning(result, language="bg")

    assert result.classification_warnings == []
    assert result.requires_final_confirmation is False
    assert result.confidence is ConfidenceLevel.HIGH


def test_bti_binding_status_calculation() -> None:
    """Own, third-party, and expired BTIs derive distinct legal status."""

    own = BTIDecision(
        bti_reference="OWN",
        issuing_country="DE",
        nomenclature_code="8504409090",
        description_of_goods="Power supply",
        classification_justification="Valid own BTI.",
        valid_from=date(2026, 1, 1),
        valid_to=date(2026, 12, 31),
        holder_match=True,
        status="VALID",
    )
    third_party = BTIDecision(
        bti_reference="OTHER",
        issuing_country="DE",
        nomenclature_code="8504409090",
        description_of_goods="Power supply",
        classification_justification="Valid third-party BTI.",
        valid_from=date(2026, 1, 1),
        valid_to=date(2026, 12, 31),
        holder_match=False,
        status="VALID",
    )
    expired = BTIDecision(
        bti_reference="OLD",
        issuing_country="DE",
        nomenclature_code="8504409090",
        description_of_goods="Power supply",
        classification_justification="Expired BTI.",
        valid_from=date(2024, 1, 1),
        valid_to=date(2025, 1, 1),
        holder_match=False,
        status="VALID",
    )

    assert own.binding_status == "binding_on_user"
    assert own.legal_weight == "binding"
    assert third_party.binding_status == "persuasive_only"
    assert third_party.legal_weight == "persuasive"
    assert expired.binding_status == "expired"
    assert expired.legal_weight == "expired"


def test_bti_holder_match_without_validity_remains_unknown() -> None:
    """An EORI match alone is not enough to treat a BTI as binding."""

    bti = BTIDecision(
        bti_reference="NO-DATES",
        issuing_country="DE",
        nomenclature_code="8504409090",
        description_of_goods="Power supply",
        classification_justification="Missing validity metadata.",
        holder_match=True,
    )

    assert bti.binding_status == "unknown"
    assert bti.legal_weight == "unknown"


def test_bti_search_by_code_marks_matching_holder_as_binding() -> None:
    """BTI search maps holder metadata and importer EORI into binding status."""

    from customs_assistant.classification.bti_search import BTISearchEngine

    engine = BTISearchEngine()
    engine.db = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.fetchall.return_value = [
        (
            "OWN-BTI",
            "DE",
            "8504409090",
            "Power supply",
            "Classified under 8504.",
            "power supply",
            "2026-01-01",
            "2027-01-01",
            "VALID",
            "EN",
            "Berlin",
            "2026-01-10",
            "Importer GmbH DE1234567890",
        )
    ]
    engine.db.conn.execute.return_value = mock_cursor

    results = engine.search_by_code(
        "8504409090",
        importer_eori="DE1234567890",
    )

    assert results[0].holder_eori == "DE1234567890"
    assert results[0].holder_match is True
    assert results[0].binding_status == "binding_on_user"


def test_classification_state_renders_bti_legal_status_and_disclaimer() -> None:
    """BTI status badges and third-party disclaimer are visible in chat UI."""

    previous_lang = get_lang()
    try:
        set_lang("en")
        html = to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "9503007001",
                        "taric_code_formatted": "9503.00.70.01",
                        "description": "Toy figure",
                        "confidence": "medium",
                        "reasoning": "Compared BTI precedents.",
                        "bti_references": [
                            _bti("DE-B", "9503007001", "toy figure").model_dump(mode="json")
                        ],
                    }
                }
            )
        ).lower()
    finally:
        set_lang(previous_lang)

    assert "persuasive only" in html
    assert "this bti is held by another party and is persuasive only" in html
    assert "does not bind customs authorities for your goods" in html


def test_candidate_workbench_surfaces_conflicting_bti_warning() -> None:
    """Candidate Workbench carries classification warnings for review."""

    result = ClassificationResult(
        taric_code="3926909790",
        taric_code_formatted="3926.90.97.90",
        description="Plastic article",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="Conflicting BTIs require review.",
        classification_warnings=[
            ClassificationWarning(
                warning_type="conflicting_bti",
                severity="review_required",
                message="Similar BTIs conflict.",
                affected_codes=["3926909790", "9503007001"],
            )
        ],
        requires_final_confirmation=True,
    )

    workbench = build_candidate_workbench(result)

    assert workbench.warnings
    assert workbench.warnings[0].warning_type == "conflicting_bti"
    assert workbench.requires_final_confirmation


def test_decision_id_changes_when_pre_classification_evidence_changes(monkeypatch) -> None:
    """Lineage incorporates the pre-classification evidence set."""

    fixed_now = datetime(2026, 5, 26, 12, 0, tzinfo=UTC)

    class FixedDateTime:
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is not None else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr(classifier_module, "datetime", FixedDateTime)
    classifier = TARICClassifier(llm_provider=MagicMock())
    item = Item(description="plastic article")
    base = {
        "taric_code": "3926909790",
        "taric_code_formatted": "3926.90.97.90",
        "description": "Plastic article",
        "confidence": ConfidenceLevel.MEDIUM,
        "reasoning": "Reasoning.",
        "pre_classification_retrieval_query_hash": "query-1",
        "pre_classification_retrieval_corpus_version": "bti-fixture-v1",
    }
    first = ClassificationResult(
        **base,
        pre_classification_evidence=[
            PreClassificationEvidence(
                candidate_code="3926909790",
                source_type="bti",
                source_reference="DE-A",
                product_similarity_summary="Similar plastic article.",
                legal_status="persuasive_only",
                reason_may_apply="Similar goods.",
                reason_may_not_apply="Third-party BTI.",
            )
        ],
    )
    second = ClassificationResult(
        **base,
        pre_classification_evidence=[
            PreClassificationEvidence(
                candidate_code="9503007001",
                source_type="bti",
                source_reference="FR-B",
                product_similarity_summary="Similar toy.",
                legal_status="persuasive_only",
                reason_may_apply="Similar goods.",
                reason_may_not_apply="Third-party BTI.",
            )
        ],
    )

    classifier._stamp_result(first, item)
    classifier._stamp_result(second, item)

    assert first.decision_id != second.decision_id
