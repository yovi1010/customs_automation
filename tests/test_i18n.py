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
    # These assertions assume en.json and bg.json have been created with the content specified in the plan.

    # Test English
    assert t("header.title", lang="en") == "Customs Assistant"
    assert t("btn.submit", lang="en") == "Submit"

    # Test fallback/default (which is 'bg')
    assert t("header.title", lang="bg") == "Митнически Асистент"

    # Test a missing key returns the key itself
    assert t("missing.key.123") == "missing.key.123"

def test_nested_keys():
    """Test nested key retrieval."""
    assert t("nav.home", lang="en") == "Home"
