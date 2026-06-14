"""Regression tests for the 2026-06-14 chat-flow audit."""

from tests.reproductions.repro_chat_audit_20260614 import (
    test_bg_valuation_missing_facts_are_parsed_from_hyphenated_reply,
    test_chat_valuation_does_not_default_transport_to_cpt,
    test_classification_panel_uses_final_leaf_text_only,
    test_origin_non_preferential_companion_is_localized,
)
