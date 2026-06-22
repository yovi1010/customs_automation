# ruff: noqa: E402
"""Reproduce OCR review submitting before the active document is confirmed."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_submit_gate_runs_after_marking_current_document() -> None:
    """The final handoff gate must run after confirming the active document."""

    source = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
    match = re.search(
        r"window\.handleBatchOcrReviewSubmit = function\(event\) \{(?P<body>.*?)\n\};",
        source,
        flags=re.DOTALL,
    )
    assert match is not None
    body = match.group("body")

    mark_idx = body.index("window.markBatchOcrDocumentConfirmed")
    gate_idx = body.index("confirmedCount >= state.total")

    assert mark_idx < gate_idx
    assert "!nextOption" in body
    assert "__batchOcrFinalSubmitInFlight" in body
    assert body.index("__batchOcrFinalSubmitInFlight = true") < body.index(
        "__batchOcrAllowFinalSubmit = true"
    )


if __name__ == "__main__":
    test_submit_gate_runs_after_marking_current_document()
