"""Reproduce generic 3901200000 and 3917 document-CN promotion failures."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "src"))

from customs_assistant.batch.declaration_classification import (  # noqa: E402
    DocumentCodeCandidateExpansion,
    classify_declaration_line,
)
from tests.batch_set1_helpers import (  # noqa: E402
    FakeClassifier,
    hostalen_classification_result,
    hostalen_line_with_classification_evidence,
)


class FakeExpansionProvider:
    """Fake document-code expansion provider for the reproduction."""

    async def expand(
        self,
        code: str,
        *,
        language: str | None = None,
    ) -> list[DocumentCodeCandidateExpansion]:
        """Return confirmed SET_1 TARIC expansion."""

        _ = language
        if code != "39012090":
            return []
        return [
            DocumentCodeCandidateExpansion(
                source_code=code,
                taric_code="3901209000",
                description="Polyethylene having a specific gravity of 0.94 or more, in primary forms",
                source_document="Bill_of_Landing.pdf",
                confidence=0.9,
            )
        ]


async def main() -> int:
    """Run the reproduction."""

    pipe_result = hostalen_classification_result(selected_code="3917211010").model_copy(
        update={
            "description": "Rigid pipes of polymers of ethylene",
            "reasoning": "Model treated HDPE PIPE wording as finished pipe.",
        },
        deep=True,
    )
    pipe_workbench = await classify_declaration_line(
        hostalen_line_with_classification_evidence(),
        classifier=FakeClassifier(pipe_result),
        document_code_expansion_provider=FakeExpansionProvider(),
    )
    pipe_selected = next(candidate.taric_code for candidate in pipe_workbench.candidates if candidate.selected)
    print("pipe_selected:", pipe_selected)
    if pipe_selected != "3901209000":
        print("FAIL: primary-form evidence did not promote confirmed 3901209000 over 3917")
        return 1

    generic_result = hostalen_classification_result().model_copy(
        update={
            "taric_code": "3901200000",
            "taric_code_formatted": "3901.20.00.00",
            "description": "Generic polymers of ethylene placeholder",
        },
        deep=True,
    )
    generic_workbench = await classify_declaration_line(
        hostalen_line_with_classification_evidence(),
        classifier=FakeClassifier(generic_result),
        document_code_expansion_provider=FakeExpansionProvider(),
    )
    generic_selected = next(candidate.taric_code for candidate in generic_workbench.candidates if candidate.selected)
    print("generic_selected:", generic_selected)
    if generic_selected != "3901209000":
        print("FAIL: confirmed 3901209000 did not supersede 3901200000")
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
