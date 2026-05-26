"""Reproduce CA-P1-019 triage truncation metadata gap."""

from __future__ import annotations

import asyncio
import json

from customs_assistant.batch.document_intelligence import DocumentTriageClassifier


class _Provider:
    """Minimal async provider for deterministic reproduction.

    Args:
        None.

    Returns:
        None.

    Raises:
        None.
    """

    async def generate(self, *_args: object, **_kwargs: object) -> str:
        """Return a high-confidence classification response.

        Args:
            *_args: Ignored positional provider arguments.
            **_kwargs: Ignored keyword provider arguments.

        Returns:
            JSON triage payload.

        Raises:
            None.
        """

        return json.dumps(
            {
                "document_type": "commercial_invoice",
                "role": "primary_goods_invoice",
                "confidence": 0.95,
                "evidence_snippets": ["Commercial Invoice"],
                "missing_signals": [],
                "recommended_extraction_profile": "invoice",
                "needs_human_review": False,
                "rationale": "Invoice evidence found.",
            }
        )


async def main() -> None:
    """Run the truncation reproduction.

    Args:
        None.

    Returns:
        None.

    Raises:
        AssertionError: If truncation metadata is not exposed.
    """

    classifier = DocumentTriageClassifier(provider=_Provider())
    decision = await classifier.classify_document(
        "Commercial Invoice\n" + ("Cargo line\n" * 1000),
        filename="long_invoice.pdf",
    )

    assert decision.text_truncated is True
    assert decision.input_chars_original > decision.input_chars_sent_to_llm
    assert "text_truncated_for_llm" in decision.missing_signals


if __name__ == "__main__":
    asyncio.run(main())
