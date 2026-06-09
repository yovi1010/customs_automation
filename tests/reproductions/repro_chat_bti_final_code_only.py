"""Reproduce chat BTI display leaking pre-classification and unrelated BTIs."""

from __future__ import annotations

import sys
from pathlib import Path

from fasthtml.core import to_xml

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from app.i18n import get_lang, set_lang
from app.pages.chat.fasthtml_routes import ClassificationState


def render_fixture() -> str:
    """Render a chat classification with final-code and pre-classification BTIs."""

    previous_lang = get_lang()
    try:
        set_lang("en")
        return to_xml(
            ClassificationState(
                {
                    "classification": {
                        "taric_code": "8507600090",
                        "taric_code_formatted": "8507.60.00.90",
                        "description": "Lithium-ion accumulators",
                        "confidence": "medium",
                        "reasoning": "GIR 1; heading 8507 covers accumulators.",
                        "classification_warnings": [
                            {
                                "warning_type": "conflicting_bti",
                                "message": (
                                    "Similar BTI precedents point to different candidate codes "
                                    "(8507600090, 85444290). Manual review or an own BTI "
                                    "application is recommended."
                                ),
                                "affected_codes": ["8507600090", "85444290"],
                                "source_references": ["PRE-A", "PRE-B"],
                            }
                        ],
                        "bti_references": [
                            {
                                "bti_reference": "FINAL-A",
                                "issuing_country": "DE",
                                "nomenclature_code": "8507600090",
                                "description_of_goods": "Lithium-ion accumulator.",
                                "classification_justification": "GIR 1 and GIR 6.",
                                "status": "VALID",
                                "binding_status": "persuasive_only",
                            },
                            {
                                "bti_reference": "UNRELATED-FINAL",
                                "issuing_country": "FR",
                                "nomenclature_code": "85444290",
                                "description_of_goods": "Cable fitted with connectors.",
                                "classification_justification": "GIR 1 and GIR 6.",
                                "status": "VALID",
                                "binding_status": "persuasive_only",
                            },
                        ],
                        "pre_classification_evidence": [
                            {
                                "candidate_code": "8507600090",
                                "source_type": "bti",
                                "source_reference": "PRE-A",
                                "member_state": "DE",
                                "product_similarity_summary": "Lithium-ion battery precedent.",
                                "legal_status": "persuasive_only",
                                "reason_may_apply": "Similar battery goods.",
                                "reason_may_not_apply": "Third-party BTI.",
                            },
                            {
                                "candidate_code": "85444290",
                                "source_type": "bti",
                                "source_reference": "PRE-B",
                                "member_state": "FR",
                                "product_similarity_summary": "Cable with battery pack.",
                                "legal_status": "persuasive_only",
                                "reason_may_apply": "Contains electrical assembly.",
                                "reason_may_not_apply": "Not an accumulator.",
                            },
                        ],
                    }
                }
            )
        )
    finally:
        set_lang(previous_lang)


def main() -> None:
    """Assert chat only shows active BTIs related to the final TARIC code."""

    html = render_fixture().lower()

    assert "final-a" in html
    assert "unrelated-final" not in html
    assert "pre-classification bti candidates" not in html
    assert "pre-a" not in html
    assert "pre-b" not in html
    assert "similar bti precedents point to different candidate codes" not in html


if __name__ == "__main__":
    main()
