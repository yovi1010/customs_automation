"""Reproduce Bulgarian chat language leakage in classification UI and caches."""

from __future__ import annotations

from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.chat.fasthtml_routes import ClassificationState
from customs_assistant.classification.classifier import TARICClassifier
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, PreClassificationEvidence
from customs_assistant.costs import classification_cache_key, retrieval_cache_key


def test_bulgarian_classification_panel_uses_localized_chrome() -> None:
    """Bulgarian result panels should not expose English UI chrome labels."""

    try:
        set_lang("bg")
        html = to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "8507600048",
                        "taric_code_formatted": "8507.60.00.48",
                        "description": "Литиево-йонна батерия за лаптоп",
                        "confidence": "medium",
                        "reasoning": "Класифицирано по характеристиките на стоката.",
                        "classification_warnings": [
                            {"message": "Нужен е преглед на приложимите бележки."}
                        ],
                    },
                    "ecj_rulings": [
                        {
                            "case_number": "62008CJ0016",
                            "title": "62008CJ0016",
                            "summary": "Summary of the Judgment Common Customs Tariff headings must be interpreted.",
                            "relevance": "Similarity score: 0.55",
                            "relevance_score": 0.9,
                            "product_overlap_score": 0.5,
                            "official_source_verified": True,
                            "heading_match": True,
                            "classification_issue_match": True,
                        }
                    ],
                },
                include_header=False,
            )
        )

        assert "Средна увереност" in html
        assert "Източници: 1 TARIC" in html
        assert "Източници и решения" not in html
        assert "Глава 85" in html
        assert "Позиция 85.07" in html
        assert "Подпозиция 8507.60" in html
        assert "КН код 8507.60.00" in html
        assert "Medium Confidence" not in html
        assert "Sources &amp; decisions" not in html
        assert "Chapter 85" not in html
        assert "Heading 85.07" not in html
        assert "Subheading 8507.60" not in html
        assert "CN Code 8507.60.00" not in html
        assert "Summary of the Judgment" in html
        assert "Резюмето на източника не е налично на български." not in html
    finally:
        set_lang("en")


def test_classification_decision_cache_is_language_sensitive() -> None:
    """Localized descriptions/reasoning must not be reused across languages."""

    english = classification_cache_key(
        description="lithium ion battery",
        material=None,
        intended_use=None,
        chapter_hint="85",
        taric_version="2026-05-26",
        language="en",
    )
    bulgarian = classification_cache_key(
        description="lithium ion battery",
        material=None,
        intended_use=None,
        chapter_hint="85",
        taric_version="2026-05-26",
        language="bg",
    )

    assert english.cache_key != bulgarian.cache_key


def test_retrieval_cache_is_language_sensitive() -> None:
    """ECJ/BTI localized summaries and ranking should not cross language caches."""

    english = retrieval_cache_key(
        retrieval_type="ecj",
        code="8507600048",
        description="lithium ion battery",
        taric_version="2026-05-26",
        language="en",
    )
    bulgarian = retrieval_cache_key(
        retrieval_type="ecj",
        code="8507600048",
        description="lithium ion battery",
        taric_version="2026-05-26",
        language="bg",
    )

    assert english.cache_key != bulgarian.cache_key


def test_bulgarian_classifier_precedent_warnings_are_localized() -> None:
    """Deterministic classifier warnings should not append English text in Bulgarian chat."""

    classifier = TARICClassifier.__new__(TARICClassifier)
    result = ClassificationResult(
        taric_code="7214200010",
        taric_code_formatted="7214.20.00.10",
        description="Арматурна стомана",
        confidence=ConfidenceLevel.MEDIUM,
        reasoning="Класификация въз основа на характеристиките.",
        pre_classification_evidence=[
            PreClassificationEvidence(
                candidate_code="8507600048",
                source_type="bti",
                source_reference="DE-BTI-1",
                product_similarity_summary="Подобни стоки.",
                legal_status="binding_on_user",
                reason_may_apply="Подобен продукт.",
                reason_may_not_apply="Различни характеристики.",
            )
        ],
    )

    classifier._apply_precedent_selection_warning(result, language="bg")

    assert result.confidence == ConfidenceLevel.LOW
    assert "Увереността е понижена" in (result.confidence_reasoning or "")
    assert "Необходим е ръчен преглед" in (result.final_confirmation_reason or "")
    assert "Confidence downgraded" not in (result.confidence_reasoning or "")
    assert "Manual review" not in (result.final_confirmation_reason or "")
    assert TARICClassifier._additional_digit_ambiguity_note(
        "72142000",
        ["7214200010", "7214200020"],
        "bg",
    ).startswith("Под 72142000 има няколко 10-цифрени ТАРИК кода")
