"""Reproduce SPR-074 classification review reason handling."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(SRC_DIR))

from customs_assistant.batch.declaration_classification import (  # noqa: E402
    classify_declaration_line,
)
from customs_assistant.batch.declaration_lines import (  # noqa: E402
    ClassificationEvidenceIndicator,
    ClassificationEvidenceProfile,
    DocumentSuppliedClassificationCode,
    NormalizedDeclarationLine,
)
from customs_assistant.batch.document_intelligence import DocumentType  # noqa: E402
from customs_assistant.core.models import ClassificationResult, ConfidenceLevel, EvidenceConflict  # noqa: E402


class FakeClassifier:
    """Return one deterministic classification result."""

    def __init__(self, result: ClassificationResult) -> None:
        """Initialize with the desired result."""

        self.result = result

    async def classify(self, item: object) -> ClassificationResult:
        """Return the configured classification result."""

        _ = item
        return self.result


async def main() -> None:
    """Run the reproduction assertions."""

    typo_workbench = await classify_declaration_line(
        _hdpe_line_with_temporary_storage_typo(),
        classifier=FakeClassifier(_hdpe_result()),
    )
    typo_actions = {action.action_id: action for action in typo_workbench.review_actions}
    assert typo_workbench.candidates[0].taric_code == "3901209000"
    assert "classification_evidence_conflict" not in typo_actions
    assert typo_actions["source_document_description_typo"].blocking is False

    form_workbench = await classify_declaration_line(
        _hdpe_line_with_finished_pipe_dimensions(),
        classifier=FakeClassifier(_hdpe_result()),
    )
    assert any(
        action.action_id == "physical_form_conflict" and action.blocking
        for action in form_workbench.review_actions
    )

    code_conflict_workbench = await classify_declaration_line(
        _line_with_competing_source_codes(),
        classifier=FakeClassifier(_hdpe_result()),
    )
    assert any(
        action.action_id == "competing_tariff_code_conflict" and action.blocking
        for action in code_conflict_workbench.review_actions
    )
    assert _action_count(code_conflict_workbench.review_actions, "competing_tariff_code_conflict") == 1

    deterministic_workbench = await classify_declaration_line(
        _hdpe_line_with_temporary_storage_typo().model_copy(
            update={
                "classification_evidence": _hdpe_line_with_temporary_storage_typo().classification_evidence.model_copy(
                    update={"contradictions": []},
                    deep=True,
                )
            },
            deep=True,
        ),
        classifier=FakeClassifier(_hdpe_result()),
    )
    deterministic_actions = {action.action_id for action in deterministic_workbench.review_actions}
    assert "reviewer_decision_required" in deterministic_actions
    assert "classification_evidence_conflict" not in deterministic_actions


def _hdpe_result() -> ClassificationResult:
    return ClassificationResult(
        taric_code="3901209000",
        taric_code_formatted="3901.20.90.00",
        description="Polyethylene having a specific gravity of 0.94 or more, in primary forms",
        confidence=ConfidenceLevel.HIGH,
        confidence_reasoning="Invoice, packing, and inspection evidence identify HDPE in primary forms.",
        reasoning="Deterministic Chapter 39 primary-form guardrail selected 3901209000.",
        selection_decision_source="chapter39_primary_form_guardrail",
    )


def _hdpe_line_with_temporary_storage_typo() -> NormalizedDeclarationLine:
    return NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="goods-001",
        description="HOSTALEN CRP100 BLACK HDPE granules",
        hs_code="39012090",
        classification_evidence=ClassificationEvidenceProfile(
            line_id="decl-line-001",
            material_family="polyethylene",
            polymer_type="HDPE",
            document_hs_codes=[
                DocumentSuppliedClassificationCode(
                    code="39012090",
                    source_document="Bill_of_Landing.pdf",
                    document_type=DocumentType.BILL_OF_LADING,
                    evidence_strength="decisive",
                )
            ],
            primary_form_indicators=[
                ClassificationEvidenceIndicator(
                    indicator_type="primary_form",
                    value="bags",
                    source_document="packing_list.pdf",
                    evidence_strength="decisive",
                )
            ],
            contradictions=[
                EvidenceConflict(
                    field_key="goods.description",
                    values=["HDPE polyethylene", "polystyrene"],
                    severity="review_required",
                    explanation=(
                        "Temporary storage document says polystyrene, while invoice, packing list, "
                        "inspection certificate, B/L, and origin documents identify HDPE/polyethylene."
                    ),
                )
            ],
        ),
    )


def _hdpe_line_with_finished_pipe_dimensions() -> NormalizedDeclarationLine:
    line = _hdpe_line_with_temporary_storage_typo()
    return line.model_copy(
        update={
            "classification_evidence": line.classification_evidence.model_copy(
                update={
                    "contradictions": [],
                    "finished_article_indicators": [
                        ClassificationEvidenceIndicator(
                            indicator_type="finished_article",
                            value="diameter 110 mm",
                            source_document="technical_sheet.pdf",
                            evidence_strength="decisive",
                        )
                    ],
                },
                deep=True,
            )
        },
        deep=True,
    )


def _line_with_competing_source_codes() -> NormalizedDeclarationLine:
    line = _hdpe_line_with_temporary_storage_typo()
    return line.model_copy(
        update={
            "classification_evidence": line.classification_evidence.model_copy(
                update={
                    "contradictions": [
                        EvidenceConflict(
                            field_key="goods.document_hs_code",
                            values=["39012090", "39172110"],
                            severity="blocked",
                            explanation="Linked source documents contain competing HS/CN codes.",
                        )
                    ],
                    "document_hs_codes": [
                        DocumentSuppliedClassificationCode(
                            code="39012090",
                            source_document="Bill_of_Landing.pdf",
                            document_type=DocumentType.BILL_OF_LADING,
                            evidence_strength="decisive",
                        ),
                        DocumentSuppliedClassificationCode(
                            code="39172110",
                            source_document="technical_sheet.pdf",
                            document_type=DocumentType.TECHNICAL_SHEET,
                            evidence_strength="decisive",
                        ),
                    ],
                },
                deep=True,
            )
        },
        deep=True,
    )


def _action_count(actions: list[object], action_id: str) -> int:
    return sum(1 for action in actions if getattr(action, "action_id", "") == action_id)


if __name__ == "__main__":
    asyncio.run(main())
