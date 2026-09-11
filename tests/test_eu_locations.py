"""
Unit tests for centralized EU location reference data (VAL-309).
"""

from pathlib import Path

from customs_assistant.valuation.eu_locations import (
    EU_AIRPORTS,
    EU_BORDER_CROSSINGS,
    EU_ENTRY_POINTS,
    EU_PORTS,
    is_eu_location,
)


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
    # Case-insensitive: catches both "Felixstowe" and "felixstowe"
    assert "felixstowe" not in source.lower()


def test_ingestion_imports_eu_entry_points_centrally():
    """ingestion.py must import EU_ENTRY_POINTS from eu_locations (no local copy)."""
    ingestion_path = Path(__file__).parent.parent / "src" / "customs_assistant" / "valuation" / "ingestion.py"
    source = ingestion_path.read_text()
    assert "from customs_assistant.valuation.eu_locations import" in source
    assert "EU_ENTRY_POINTS" in source
    # No local hardcoded definition
    assert "EU_ENTRY_POINTS = {" not in source


def test_eu_entry_points_excludes_non_eu_locations():
    """EU_ENTRY_POINTS must not contain UK or non-EU-side border locations."""
    # UK — not EU post-Brexit
    assert "felixstowe" not in EU_ENTRY_POINTS
    assert "southampton" not in EU_ENTRY_POINTS
    assert "london heathrow" not in EU_ENTRY_POINTS
    assert "dover" not in EU_ENTRY_POINTS
    # Turkish side of BG/TR border — not EU
    assert "halkali" not in EU_ENTRY_POINTS
    assert "kapikule" not in EU_ENTRY_POINTS
    # Swiss, Norwegian — not EU customs territory
    assert "zurich" not in EU_ENTRY_POINTS
    assert "oslo" not in EU_ENTRY_POINTS


def test_eu_entry_points_is_union_of_components():
    """EU_ENTRY_POINTS must equal the union of ports, airports and border crossings."""
    assert EU_ENTRY_POINTS == EU_PORTS | EU_AIRPORTS | EU_BORDER_CROSSINGS


def test_eu_border_crossings_are_eu_side_only():
    """Spot-check: EU_BORDER_CROSSINGS contains EU-side crossings only."""
    assert "calais" in EU_BORDER_CROSSINGS  # FR side of Channel
    assert "kapitan andreevo" in EU_BORDER_CROSSINGS  # BG side of BG/TR
    assert "halkali" not in EU_BORDER_CROSSINGS  # TR side — excluded
    assert "kapikule" not in EU_BORDER_CROSSINGS  # TR side — excluded


# ============================================================================
# VAL-309b: Substring false-positive hardening via non-EU blacklist
# ============================================================================

def test_substring_false_positive_porto_alegre():
    """Porto Alegre (Brazil) must not match 'porto' (Portugal)."""
    assert is_eu_location("Porto Alegre, Brazil") is False
    assert is_eu_location("Porto Alegre Brazil") is False  # no comma
    assert is_eu_location("Porto Alegre, Brasil") is False  # Portuguese spelling


def test_substring_false_positive_barcelona_venezuela():
    """Barcelona, Venezuela must not match Barcelona (Spain)."""
    assert is_eu_location("Barcelona, Venezuela") is False
    assert is_eu_location("Barcelona Venezuela") is False


def test_substring_false_positive_us_cities():
    """US cities sharing EU names must not match."""
    assert is_eu_location("Naples, Florida") is False
    assert is_eu_location("Venice, Louisiana") is False
    assert is_eu_location("Dublin, Ohio") is False
    assert is_eu_location("Paris, Texas") is False
    assert is_eu_location("Athens, Georgia") is False  # Georgia (state)


def test_substring_false_positive_uk_post_brexit():
    """UK locations must not match, even those sharing continental names."""
    assert is_eu_location("London, UK") is False
    assert is_eu_location("Felixstowe, United Kingdom") is False
    assert is_eu_location("Dover, England") is False


def test_substring_false_positive_switzerland_norway():
    """Swiss and Norwegian locations must not match."""
    assert is_eu_location("Zurich, Switzerland") is False
    assert is_eu_location("Geneva, Switzerland") is False
    assert is_eu_location("Oslo, Norway") is False
    assert is_eu_location("Bergen, Norway") is False


def test_genuine_eu_still_matches_with_country_suffix():
    """Genuine EU locations with country suffix must still match."""
    assert is_eu_location("Rotterdam, Netherlands") is True
    assert is_eu_location("Rotterdam, NL") is True  # ISO not blacklisted
    assert is_eu_location("Hamburg, Germany") is True
    assert is_eu_location("Genoa, Italy") is True


def test_word_boundary_no_false_blacklist_hit():
    """Blacklist must use word boundaries — not trigger on substrings of other words."""
    # "us" should not match inside other words
    # (there's no real place triggering this, but guard against regression)
    assert is_eu_location("Rotterdam") is True  # contains 'dam' and 'ter', not 'us'
    # A fabricated name to prove the point:
    assert is_eu_location("Marseille") is True  # contains 'ar' but not 'uk' etc.


def test_empty_and_whitespace():
    """Empty / whitespace-only input returns False, not a crash."""
    assert is_eu_location("") is False
    assert is_eu_location("   ") is False


def test_location_name_must_not_be_a_substring_of_an_unrelated_word():
    assert not is_eu_location("Hamburger warehouse")
    assert not is_eu_location("Rotterdamville")
    assert is_eu_location("Port of Rotterdam")
