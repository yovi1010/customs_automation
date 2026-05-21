"""Checks for the SPR-016 worktree protection record."""

from __future__ import annotations

from pathlib import Path


def test_spr_016_protection_record_captures_dirty_worktree_snapshot() -> None:
    """The protection record keeps enough detail to recover local TARIC edits."""

    record = Path("verification/spr_016_taric_official_measures_worktree_protection.md").read_text(
        encoding="utf-8"
    )

    assert "C:\\Users\\vikto\\Desktop\\Taric\\taric-official-measures-v2" in record
    assert "codex/taric-official-measures-v2" in record
    assert "5f29133f53ea36c5befb719a098245100da06867" in record
    assert "src/customs_assistant/core/content/taric_measures.py" in record
    assert "tests/test_taric_measure_normalization.py" in record
    assert "tools/content_ingest/silver/normalize_taric_measures.py" in record
    assert "stash apply" in record
