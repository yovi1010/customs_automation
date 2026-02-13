"""
Test the i18n functionality.
"""
import sys
import os
from pathlib import Path
import pytest

# Add src to path if not already there
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from customs_assistant.app.i18n import t

def test_translation_keys():
    """Test that specific translation keys return the expected English text."""

    # Test English
    assert t("chat.status_received", lang="en") == "Received"
    assert t("results.bti_decisions", lang="en") == "BTI Decisions"

    # Test fallback/default (which is 'bg')
    assert t("chat.status_received", lang="bg") == "Получено"

    # Test a missing key returns the formatted fallback
    # "missing.key.123" -> "123"
    assert t("missing.key.123") == "123"

    # "some_thing.cool_key" -> "Cool Key"
    assert t("some_thing.cool_key") == "Cool Key"

def test_nested_keys():
    """Test nested key retrieval."""
    assert t("chat.status_analyzing", lang="en") == "Analyzing..."
