"""Tests for the setup_data compatibility wrapper."""

from pathlib import Path

from setup_data import _copy_file_if_distinct


def test_copy_file_if_distinct_skips_same_path(tmp_path: Path) -> None:
    """Same source and destination paths are treated as already copied."""
    source = tmp_path / "source.json"
    source.write_text('{"ok": true}', encoding="utf-8")

    _copy_file_if_distinct(source, source)

    assert source.read_text(encoding="utf-8") == '{"ok": true}'


def test_copy_file_if_distinct_copies_different_path(tmp_path: Path) -> None:
    """Different source and destination paths are copied normally."""
    source = tmp_path / "source.json"
    destination = tmp_path / "destination.json"
    source.write_text('{"ok": true}', encoding="utf-8")

    _copy_file_if_distinct(source, destination)

    assert destination.read_text(encoding="utf-8") == '{"ok": true}'
