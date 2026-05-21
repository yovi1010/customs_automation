"""Tests for the SPR-019 worktree protection checklist tool."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.worktree_protection_check import (
    StatusSummary,
    WorktreeProtectionReport,
    parse_ahead_behind,
    parse_porcelain_status,
    render_markdown,
    report_to_json,
)


def test_parse_porcelain_status_separates_tracked_untracked_and_ignored() -> None:
    """Porcelain status parsing preserves the risk categories needed for cleanup."""

    summary = parse_porcelain_status(
        "\n".join(
            [
                " M src/customs_assistant/core/config.py",
                "A  tests/test_new_guard.py",
                "?? verification/local_notes.md",
                "!! .pytest_cache/",
            ]
        )
    )

    assert summary.is_dirty is True
    assert summary.tracked_changes == (
        " M src/customs_assistant/core/config.py",
        "A  tests/test_new_guard.py",
    )
    assert summary.untracked_files == ("verification/local_notes.md",)
    assert summary.ignored_files == (".pytest_cache/",)


def test_parse_ahead_behind_returns_ahead_then_behind() -> None:
    """Git rev-list emits behind first, but the report exposes ahead first."""

    assert parse_ahead_behind("3\t2\n") == (2, 3)


def test_parse_ahead_behind_rejects_unexpected_output() -> None:
    """Malformed Git output should not be silently converted into false safety."""

    with pytest.raises(ValueError, match="Expected two rev-list counts"):
        parse_ahead_behind("not-a-count")


def test_render_markdown_flags_dirty_uncontained_worktree() -> None:
    """The checklist should make cleanup blockers obvious to a human reviewer."""

    report = WorktreeProtectionReport(
        worktree_path=Path("/repo/ticket-SPR-019"),
        branch="ticket-SPR-019",
        base_ref="master",
        status=StatusSummary(
            tracked_changes=(" M tools/worktree_protection_check.py",),
            untracked_files=("scratch.md",),
        ),
        upstream="origin/ticket-SPR-019",
        ahead_base=2,
        behind_base=1,
        contained_in_base=False,
    )

    rendered = render_markdown(report)

    assert "Summary: `NEEDS ATTENTION`" in rendered
    assert "- [ ] Worktree path: `" in rendered
    assert "- [ ] Branch: `ticket-SPR-019`" in rendered
    assert "- [ ] Dirty status: `dirty`" in rendered
    assert "- [ ] Upstream: `origin/ticket-SPR-019`" in rendered
    assert "- [ ] Ahead/behind `master`: `2 ahead, 1 behind`" in rendered
    assert "- [ ] Branch already contained in `master`: `no`" in rendered
    assert "- `scratch.md`" in rendered
    assert "it never stashes, checks out, resets, deletes, prunes, or pushes" in rendered


def test_report_to_json_marks_clean_contained_worktree_clear() -> None:
    """A clean branch contained in master should serialize as safe to consider cleanup."""

    report = WorktreeProtectionReport(
        worktree_path=Path("/repo/old-ticket"),
        branch="old-ticket",
        base_ref="master",
        status=StatusSummary(tracked_changes=(), untracked_files=()),
        upstream=None,
        ahead_base=0,
        behind_base=4,
        contained_in_base=True,
    )

    payload = report_to_json(report)

    assert payload["dirty"] is False
    assert payload["upstream"] is None
    assert payload["ahead_base"] == 0
    assert payload["behind_base"] == 4
    assert payload["contained_in_base"] is True
    assert payload["needs_attention"] is False
