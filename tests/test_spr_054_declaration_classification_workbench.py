"""Tests for SPR-054 declaration classification reviewer workbench."""

from __future__ import annotations

import pytest
from fasthtml.core import to_xml

from app.i18n import set_lang
from app.pages.batch.fasthtml_routes import ItemDetailPanel
from customs_assistant.batch.declaration_classification import (
    approve_declaration_classification,
    classify_declaration_line,
)
from customs_assistant.batch.declaration_lines import NormalizedDeclarationLine
from customs_assistant.batch.models import ProcessedLineItem
from customs_assistant.core.models import Alternative, ClassificationResult, ConfidenceLevel, Item

pytestmark = pytest.mark.asyncio


class FakeClassifier:
    """Async classifier fake that records declaration item inputs."""

    def __init__(self, result: ClassificationResult) -> None:
        """Initialize fake classifier.

        Args:
            result: Classification result to return.
        """

        self.result = result
        self.items: list[Item] = []

    async def classify(self, item: Item) -> ClassificationResult:
        """Return the configured classification result.

        Args:
            item: Classification input.

        Returns:
            Configured classification result.
        """

        self.items.append(item)
        return self.result


async def test_classify_declaration_line_builds_reviewable_candidate_workbench() -> None:
    """Declaration lines classify into candidates, legal context, and approval gate."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-001",
        source_line_id="goods-001",
        sku="LAP-100",
        description="Laptop computer SKU LAP-100",
        quantity=10,
        unit="pcs",
        value="18000 EUR",
        currency="EUR",
        origin_country="VN",
        supplier="Vietnam Laptop Co",
        hs_code="847130",
    )
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="8471300000",
            taric_code_formatted="8471.30.00.00",
            description="Portable automatic data-processing machines",
            confidence=ConfidenceLevel.HIGH,
            confidence_reasoning="Description identifies a complete laptop.",
            reasoning="GIR 1 applies because heading 8471 covers portable computers.",
            alternatives=[
                Alternative(
                    code="8517620000",
                    description="Network communication apparatus",
                    reason_rejected="Rejected because the article is a complete computer.",
                )
            ],
            legal_notes_used=["Chapter 84 Note 5"],
        )
    )

    workbench = await classify_declaration_line(line, classifier=classifier)

    assert classifier.items[0].description == "Laptop computer SKU LAP-100"
    assert "Declaration line ID: decl-line-001" in (classifier.items[0].additional_context or "")
    assert [candidate.taric_code for candidate in workbench.candidates] == [
        "8471300000",
        "8517620000",
        "847130",
    ]
    assert workbench.candidates[0].hierarchy.chapter == "84"
    assert workbench.legal_notes == ["Chapter 84 Note 5"]
    assert workbench.chapter_attribute_prompts
    assert not workbench.can_advance_to_taric_enrichment
    assert {action.action_id for action in workbench.review_actions} == {
        "reviewer_decision_required",
    }

    approved = approve_declaration_classification(
        workbench,
        selected_taric_code="8471300000",
        reviewer="customs-reviewer",
    )

    assert approved.decision.status == "approved"
    assert approved.can_advance_to_taric_enrichment
    assert approved.review_actions == []


async def test_workbench_blocks_clarification_low_confidence_and_source_mismatch() -> None:
    """Risky classifier outputs produce blocking reviewer actions."""

    line = NormalizedDeclarationLine(
        line_id="decl-line-002",
        source_line_id="goods-002",
        description="Rechargeable lithium battery pack",
        origin_country="CN",
        hs_code="850760",
    )
    classifier = FakeClassifier(
        ClassificationResult(
            taric_code="8471300000",
            taric_code_formatted="8471.30.00.00",
            description="Portable automatic data-processing machines",
            confidence=ConfidenceLevel.LOW,
            confidence_reasoning="Battery composition and function are unclear.",
            missing_classification_attributes=["battery chemistry", "principal function"],
            reasoning="Best guess only; additional product details are needed.",
            legal_notes_used=[],
            needs_clarification=True,
            clarification_question="Is this a standalone battery or part of a laptop kit?",
        )
    )

    workbench = await classify_declaration_line(line, classifier=classifier)

    assert {candidate.taric_code for candidate in workbench.candidates} == {
        "8471300000",
        "850760",
    }
    assert {
        "reviewer_decision_required",
        "clarification_required",
        "low_confidence_review",
        "source_code_mismatch",
    } <= {action.action_id for action in workbench.review_actions}
    assert workbench.missing_classification_attributes == [
        "battery chemistry",
        "principal function",
    ]
    assert not workbench.can_advance_to_taric_enrichment


async def test_item_detail_panel_renders_classification_workbench() -> None:
    """Batch detail panel exposes candidates, legal notes, and review gate."""

    set_lang("en")
    item = ProcessedLineItem(
        line_number=1,
        description="Laptop computer",
        taric_code="8471300000",
        taric_description="Portable automatic data-processing machines",
        classification_confidence=ConfidenceLevel.MEDIUM,
        confidence_reasoning="Confirm screen size and configuration.",
        classification_reasoning="GIR 1 directs classification under heading 8471.",
        legal_notes=["Chapter 84 Note 5"],
        alternatives=[
            Alternative(
                code="8517620000",
                description="Network communication apparatus",
                reason_rejected="Not principally communication equipment.",
            )
        ],
    )

    html = to_xml(ItemDetailPanel("job-1", 0, item)).lower()

    assert "classification workbench" in html
    assert "8471300000" in html
    assert "8517620000" in html
    assert "chapter 84 note 5" in html
    assert "reviewer approval required" in html
