"""
Unit tests for centralized EU location reference data (VAL-309).
"""

from pathlib import Path

from customs_assistant.valuation.eu_locations import is_eu_location, EU_PORTS


def test_felixstowe_is_not_eu():
    """Felixstowe (UK) must not be treated as EU post-Brexit."""
    assert is_eu_location("Felixstowe") is False
    assert "felixstowe" not in EU_PORTS


def test_rotterdam_is_eu():
    """Rotterdam (NL) must be recognized as EU."""
    assert is_eu_location("Rotterdam") is True
    assert "rotterdam" in EU_PORTS


def test_case_insensitive():
    """Matching must be case-insensitive."""
    assert is_eu_location("ROTTERDAM") is True
    assert is_eu_location("rotterdam") is True


def test_partial_match():
    """Substring matching for compound names."""
    assert is_eu_location("Port of Rotterdam") is True
    assert is_eu_location("Amsterdam Schiphol Airport") is True


def test_non_eu_locations():
    """Non-EU locations must return False."""
    assert is_eu_location("Shanghai") is False
    assert is_eu_location("New York JFK") is False
    assert is_eu_location("Singapore") is False
    assert is_eu_location("Felixstowe, UK") is False


def test_ingestion_prompt_uses_dynamic_eu_ports():
    """The transport extraction prompt must reference EU_PORTS dynamically."""
    ingestion_path = Path(__file__).parent.parent / "src" / "customs_assistant" / "valuation" / "ingestion.py"
    source = ingestion_path.read_text()
    assert "EU_PORTS" in source
    assert "Felixstowe" not in source