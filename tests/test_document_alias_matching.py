import random
import string

from customs_assistant.batch.document_intelligence import DocumentTriageClassifier, DocumentType
from customs_assistant.batch.document_intelligence.signal_dictionaries import match_trade_token


def test_longest_alias_wins_for_document_type_fallback() -> None:
    """Malformed LLM fallback should prefer freight invoice over invoice."""

    classifier = DocumentTriageClassifier(llm_fallback_enabled=False)

    parsed = classifier._fallback_parse_response("This is a freight invoice with confidence 0.82.")

    assert parsed["document_type"] == DocumentType.FREIGHT_INVOICE.value


def test_word_boundary_behavior_for_short_trade_tokens() -> None:
    """Short aliases should not match inside longer words."""

    assert match_trade_token("BOM components", ["bom"]) is not None
    assert match_trade_token("CMR road note", ["cmr"]) is not None
    assert match_trade_token("AWB number 123", ["awb"]) is not None
    assert match_trade_token("embolic shock", ["bom"]) is None
    assert match_trade_token("bombay shipment", ["bom"]) is None
    assert match_trade_token("CMRO shipment", ["cmr"]) is None
    assert match_trade_token("awesome awb-like text without airway bill context", ["awb"]) is None


def test_punctuation_variants_for_trade_tokens() -> None:
    """Punctuation variants used in transport docs should still match."""

    assert match_trade_token("C.M.R. INTERNATIONAL", ["cmr"]) is not None
    assert match_trade_token("A.W.B. 123-456", ["awb"]) is not None
    assert match_trade_token("B/L No OCEAN-1", ["b/l", "bl"]) is not None
    assert match_trade_token("BL No OCEAN-1", ["bl"]) is not None
    assert match_trade_token("Bill of Lading", ["bill of lading", "bl"]) is not None
    assert match_trade_token("BLT service note", ["bl"]) is None
    assert match_trade_token("Payment Terms: BL+150", ["bl"]) is None


def test_random_words_containing_short_tokens_do_not_match() -> None:
    """Fuzz short-token substrings embedded in random words."""

    random.seed(7)
    aliases = ["bom", "cmr", "awb"]
    for token in aliases:
        for _ in range(50):
            prefix = "".join(random.choice(string.ascii_lowercase) for _ in range(4))
            suffix = "".join(random.choice(string.ascii_lowercase) for _ in range(4))
            assert match_trade_token(f"{prefix}{token}{suffix}", [token]) is None
