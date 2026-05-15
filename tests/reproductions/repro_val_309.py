"""
VAL-309: Centralize & Correct EU Location Reference Data

Reproduction test: verifies that:
1. Felixstowe (UK) is NOT recognized as an EU location.
2. Rotterdam (NL) IS recognized as an EU location.
3. The ingestion prompt dynamically references the centralized EU_PORTS set
   instead of a hardcoded (and incorrect) list.
"""

from customs_assistant.valuation.eu_locations import EU_PORTS, is_eu_location


def test_felixstowe_is_not_eu():
    """
    BEFORE FIX: Felixstowe appeared in the hardcoded prompt list as an EU entry
    port, despite being in the UK (post-Brexit, not EU customs territory).

    AFTER FIX: is_eu_location('Felixstowe') returns False.
    """
    assert is_eu_location("Felixstowe") is False, (
        "Felixstowe (UK) must NOT be treated as an EU location"
    )
    assert "felixstowe" not in EU_PORTS, (
        "felixstowe must not be present in EU_PORTS set"
    )


def test_rotterdam_is_eu():
    """
    A major EU port must still be recognized.
    """
    assert is_eu_location("Rotterdam") is True
    assert "rotterdam" in EU_PORTS


def test_case_insensitive_matching():
    """
    Matching must work regardless of case.
    """
    assert is_eu_location("ROTTERDAM") is True
    assert is_eu_location("rotterdam") is True
    assert is_eu_location("Rotterdam Port") is True


def test_non_eu_location():
    """
    A clearly non-EU location must return False.
    """
    assert is_eu_location("Shanghai") is False
    assert is_eu_location("New York JFK") is False


def test_prompt_uses_dynamic_eu_ports_list():
    """
    The extraction prompt in ingestion.py must format dynamically from the
    centralized EU_PORTS set, ensuring the prompt and preprocessor can
    never drift.
    """
    import inspect

    from customs_assistant.valuation.ingestion import ValuationIngestionService

    source = inspect.getsource(ValuationIngestionService.extract_transport_data)
    assert "EU_PORTS" in source, (
        "extract_transport_data must reference EU_PORTS dynamically, not a hardcoded list"
    )
    assert "Felixstowe" not in source, (
        "Hardcoded 'Felixstowe' must not remain in the prompt source"
    )
